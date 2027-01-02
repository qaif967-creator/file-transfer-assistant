package com.filetransfer.node;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.EncodeHintType;
import com.google.zxing.common.BitMatrix;
import com.google.zxing.qrcode.QRCodeWriter;

import java.io.BufferedInputStream;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.FilterInputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * Pure-Java HTTP/1.1 + WebSocket (RFC6455) server for Android peer node.
 * - Zero Android framework dependencies (testable on desktop JDK).
 * - Group key auth: loopback requests exempt; non-loopback require X-Group-Key / Bearer / ld_gk cookie.
 * - Never trusts X-Forwarded-For to grant loopback exemption.
 * - HTTP responses close connections (Connection: close) for predictable socket lifecycle on Android.
 */
public class PeerHttpServer {
    private final String bindHost;
    private final int preferredPort;
    private final PeerNodeEngine engine;
    private final PeerStore store;
    private final NodeFileAdapter adapter;

    private ServerSocket serverSocket;
    private volatile int boundPort = 0;
    private volatile boolean running = false;
    private ExecutorService pool;
    private Thread acceptThread;

    private static final int KEEP_ALIVE_TIMEOUT_MS = 15000;
    private static final int KEEP_ALIVE_MAX_REQS = 100;
    private final Set<Socket> openSockets = Collections.newSetFromMap(new ConcurrentHashMap<Socket, Boolean>());
    private final Set<WsSession> wsSessions = Collections.newSetFromMap(new ConcurrentHashMap<WsSession, Boolean>());

    private static final String[] IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"};

    private static final class WsSession {
        final Socket socket;
        final InputStream in;
        final OutputStream out;
        final Object writeLock = new Object();
        volatile boolean open = true;
        volatile String deviceId = "";
        volatile String deviceName = "未知设备";
        volatile String deviceType = "unknown";

        WsSession(Socket s, InputStream in, OutputStream out) {
            this.socket = s; this.in = in; this.out = out;
        }

        void sendText(String text) {
            byte[] payload = text.getBytes(StandardCharsets.UTF_8);
            synchronized (writeLock) {
                if (!open) return;
                try {
                    writeFrame(out, 0x1, payload);
                    out.flush();
                } catch (IOException e) {
                    closeQuiet();
                }
            }
        }

        void sendRaw(int opcode, byte[] payload) {
            synchronized (writeLock) {
                if (!open) return;
                try {
                    writeFrame(out, opcode, payload);
                    out.flush();
                } catch (IOException e) {
                    closeQuiet();
                }
            }
        }

        void closeQuiet() {
            open = false;
            try { socket.close(); } catch (IOException ignored) { }
        }
    }

    private static final class HttpResult {
        int status = 200;
        String contentType = "application/json; charset=utf-8";
        byte[] body;
        File file;
        long offset;
        long length;
        final Map<String, String> headers = new LinkedHashMap<String, String>();

        static HttpResult json(int status, Object obj) {
            HttpResult r = new HttpResult();
            r.status = status;
            r.contentType = "application/json; charset=utf-8";
            r.body = LdJson.stringify(obj).getBytes(StandardCharsets.UTF_8);
            return r;
        }

        static HttpResult text(int status, String contentType, String text) {
            HttpResult r = new HttpResult();
            r.status = status;
            r.contentType = contentType;
            r.body = (text == null ? "" : text).getBytes(StandardCharsets.UTF_8);
            return r;
        }

        static HttpResult bytes(int status, String contentType, byte[] body) {
            HttpResult r = new HttpResult();
            r.status = status;
            r.contentType = contentType;
            r.body = body != null ? body : new byte[0];
            return r;
        }

        static HttpResult err(int status, String code, String detail) {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("detail", detail);
            m.put("code", code);
            return json(status, m);
        }
    }

    /**
     * Non-greedy rewindable stream wrapper.
     * Unlike JDK PushbackInputStream (which keeps blocking on the socket to fill a bulk read even
     * after returning pushed-back bytes), this returns buffered bytes immediately if available.
     */
    private static final class RewindInputStream extends FilterInputStream {
        private byte[] pre = new byte[131072];
        private int count = 0;

        RewindInputStream(InputStream in) {
            super(in);
        }

        @Override public int read() throws IOException {
            if (count > 0) {
                int v = pre[0] & 0xFF;
                if (count > 1) System.arraycopy(pre, 1, pre, 0, count - 1);
                count--;
                return v;
            }
            return in.read();
        }

        @Override public int read(byte[] b, int off, int len) throws IOException {
            if (len <= 0) return 0;
            if (count > 0) {
                int k = Math.min(len, count);
                System.arraycopy(pre, 0, b, off, k);
                if (count > k) System.arraycopy(pre, k, pre, 0, count - k);
                count -= k;
                return k;
            }
            return in.read(b, off, len);
        }

        public void unread(byte[] b, int off, int len) throws IOException {
            if (len <= 0) return;
            if (count + len > pre.length) {
                byte[] grown = new byte[Math.max(pre.length * 2, count + len + 65536)];
                System.arraycopy(pre, 0, grown, 0, count);
                pre = grown;
            }
            System.arraycopy(pre, 0, pre, len, count);
            System.arraycopy(b, off, pre, 0, len);
            count += len;
        }
    }

    private static final class MpFilePart {
        File tmpFile;
        String originalName;
        long size;
    }

    private static final class MpResult {
        final Map<String, String> fields = new HashMap<String, String>();
        MpFilePart file;
        List<File> cleanup = new ArrayList<File>();
    }

    public PeerHttpServer(int preferredPort, String bindHost, PeerNodeEngine engine) {
        this.preferredPort = preferredPort;
        this.bindHost = bindHost == null ? "0.0.0.0" : bindHost;
        this.engine = engine;
        this.store = engine.getStore();
        this.adapter = engine.getAdapter();
    }

    public int getPort() { return boundPort; }

    public void start() throws IOException {
        int maxAttempts = 31;
        IOException lastErr = null;
        for (int i = 0; i < maxAttempts; i++) {
            int p = preferredPort + i;
            try {
                ServerSocket ss = new ServerSocket();
                ss.setReuseAddress(true);
                ss.bind(new InetSocketAddress(bindHost, p), 128);
                serverSocket = ss;
                boundPort = ((InetSocketAddress) ss.getLocalSocketAddress()).getPort();
                lastErr = null;
                break;
            } catch (IOException e) {
                lastErr = e;
            }
        }
        if (lastErr != null) throw lastErr;

        pool = Executors.newCachedThreadPool(new ThreadFactory() {
            private int n = 0;
            @Override public synchronized Thread newThread(Runnable r) {
                Thread t = new Thread(r, "ld-http-conn-" + (++n));
                t.setDaemon(true);
                return t;
            }
        });
        running = true;
        acceptThread = new Thread(new Runnable() {
            @Override public void run() {
                while (running) {
                    try {
                        Socket s = serverSocket.accept();
                        s.setTcpNoDelay(true);
                        s.setSoTimeout(20000);
                        openSockets.add(s);
                        pool.execute(new Runnable() {
                            @Override public void run() { handleConn(s); }
                        });
                    } catch (SocketException se) {
                        if (!running) break;
                    } catch (Exception e) {
                        if (!running) break;
                    }
                }
            }
        }, "ld-http-accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
    }

    public void stop() {
        running = false;
        try { if (serverSocket != null) serverSocket.close(); } catch (Exception ignored) { }
        for (WsSession s : new ArrayList<WsSession>(wsSessions)) s.closeQuiet();
        for (Socket s : new ArrayList<Socket>(openSockets)) {
            try { s.close(); } catch (Exception ignored) { }
        }
        openSockets.clear();
        wsSessions.clear();
        if (pool != null) pool.shutdownNow();
    }

    public String firstBrowserSenderId() {
        for (WsSession s : wsSessions) {
            if (s.deviceId != null && s.deviceId.length() > 0) return s.deviceId;
        }
        return null;
    }

    public void broadcastText(String text) {
        for (WsSession s : new ArrayList<WsSession>(wsSessions)) {
            if (s.open) s.sendText(text);
        }
    }

    // ================= 连接与请求处理 =================
    private void handleConn(Socket s) {
        RewindInputStream in = null;
        OutputStream out = null;
        try {
            s.setSoTimeout(KEEP_ALIVE_TIMEOUT_MS);
            in = new RewindInputStream(new BufferedInputStream(s.getInputStream(), 262144));
            out = s.getOutputStream();
            String remoteIp = s.getInetAddress() != null ? s.getInetAddress().getHostAddress() : "127.0.0.1";
            boolean loopback = s.getInetAddress() != null && s.getInetAddress().isLoopbackAddress();

            for (int reqIdx = 0; reqIdx < KEEP_ALIVE_MAX_REQS; reqIdx++) {
                String reqLine;
                try {
                    reqLine = readLine(in, 16384);
                } catch (SocketTimeoutException ste) {
                    break;
                }
                if (reqLine == null || reqLine.trim().length() == 0) break;
                String[] toks = reqLine.trim().split(" ");
                if (toks.length < 2) {
                    writeResult(out, HttpResult.err(400, "INVALID_MESSAGE", "bad request line"), false, false);
                    break;
                }
                String method = toks[0].toUpperCase(Locale.US);
                String target = toks[1];
                String proto = toks.length >= 3 ? toks[2].toUpperCase(Locale.US) : "HTTP/1.0";
                Map<String, String> headers = readHeaders(in);

                String rawPath = target;
                String queryStr = "";
                int qIdx = target.indexOf('?');
                if (qIdx >= 0) {
                    rawPath = target.substring(0, qIdx);
                    queryStr = target.substring(qIdx + 1);
                }
                String path = decodePath(rawPath);
                Map<String, String> query = parseFormEncoded(queryStr);

                // WebSocket upgrade
                String upgrade = headers.get("upgrade");
                if (path.equals("/ws") && upgrade != null && upgrade.toLowerCase(Locale.US).contains("websocket")) {
                    if (!isAuthorized(headers, loopback)) {
                        writeResult(out, HttpResult.err(401, "UNAUTHORIZED", "WebSocket unauthorized"), false, false);
                        break;
                    }
                    String key = headers.get("sec-websocket-key");
                    if (key == null || key.length() == 0) {
                        writeResult(out, HttpResult.err(400, "INVALID_MESSAGE", "missing Sec-WebSocket-Key"), false, false);
                        break;
                    }
                    s.setSoTimeout(0);
                    doWebSocket(s, in, out, key.trim(), headers);
                    break;
                }

                if (!isAuthorized(headers, loopback) && !isExempt(method, path)) {
                    String code = path.equals("/api/info") ? "PAIR_REQUIRED" : "UNAUTHORIZED";
                    writeResult(out, HttpResult.err(401, code, "未授权：请先加入设备圈或携带有效群组密钥"), false, false);
                    break;
                }

                String connHdr = headers.get("connection");
                String connLower = connHdr != null ? connHdr.toLowerCase(Locale.US) : "";
                boolean clientClose = connLower.contains("close");
                boolean wantKeepAlive = !clientClose
                        && (reqIdx + 1 < KEEP_ALIVE_MAX_REQS)
                        && (proto.equals("HTTP/1.1") || connLower.contains("keep-alive"));
                // 仅在没有未消费 chunked body 时复用连接
                String te = headers.get("transfer-encoding");
                if (te != null && te.toLowerCase(Locale.US).contains("chunked")) {
                    wantKeepAlive = false;
                }

                HttpResult result = route(method, path, query, headers, in, remoteIp, loopback);
                writeResult(out, result, loopback, wantKeepAlive);
                if (!wantKeepAlive) break;
            }
        } catch (Exception e) {
            try {
                if (out != null) writeResult(out, HttpResult.err(400, "INVALID_MESSAGE", "request failed: " + e.getClass().getSimpleName()), false, false);
            } catch (Exception ignored) { }
        } finally {
            openSockets.remove(s);
            try { s.close(); } catch (Exception ignored) { }
        }
    }

    private boolean isExempt(String method, String path) {
        if (method.equals("POST") && path.equals("/api/pair")) return true;
        if (method.equals("GET")) {
            if (path.equals("/") || path.equals("/index.html")) return true;
            if (path.equals("/static/app.css") || path.equals("/static/app.js")) return true;
            if (path.equals("/apple-touch-icon.png")) return true;
            if (path.equals("/favicon-16.png") || path.equals("/favicon-16@2x.png")) return true;
        }
        return false;
    }

    private boolean isAuthorized(Map<String, String> headers, boolean loopback) {
        if (loopback) return true;
        String key = headers.get("x-group-key");
        if (key != null && engine.isGroupKeyValid(key.trim())) return true;
        String auth = headers.get("authorization");
        if (auth != null && auth.startsWith("Bearer ") && engine.isGroupKeyValid(auth.substring(7).trim())) return true;
        String cookie = cookieValue(headers.get("cookie"), "ld_gk");
        return cookie != null && engine.isGroupKeyValid(cookie);
    }

    private static String cookieValue(String cookieHeader, String name) {
        if (cookieHeader == null) return null;
        String[] parts = cookieHeader.split(";");
        for (String p : parts) {
            String t = p.trim();
            int eq = t.indexOf('=');
            if (eq > 0 && t.substring(0, eq).trim().equals(name)) {
                return t.substring(eq + 1).trim();
            }
        }
        return null;
    }

    // ================= 路由 =================
    private HttpResult route(String method, String path, Map<String, String> query, Map<String, String> headers,
                             RewindInputStream in, String remoteIp, boolean loopback) throws Exception {
        if (path.contains("..")) return HttpResult.err(404, "INVALID_MESSAGE", "not found");

        if (method.equals("GET") && (path.equals("/") || path.equals("/index.html"))) {
            InputStream ri = adapter.openWebAsset("index.html");
            if (ri == null) return HttpResult.err(404, "INVALID_MESSAGE", "index.html missing");
            byte[] data = NodeUtil.readAllBytes(ri);
            ri.close();
            HttpResult r = HttpResult.bytes(200, "text/html; charset=utf-8", data);
            r.headers.put("Cache-Control", "no-cache");
            return r;
        }

        if (method.equals("GET") && path.startsWith("/static/")) {
            String name = path.substring("/static/".length());
            if (!name.equals("app.css") && !name.equals("app.js")) return HttpResult.err(404, "INVALID_MESSAGE", "not found");
            InputStream si = adapter.openWebAsset(name);
            if (si == null) return HttpResult.err(404, "INVALID_MESSAGE", "static missing");
            byte[] data = NodeUtil.readAllBytes(si);
            si.close();
            HttpResult r = HttpResult.bytes(200, name.endsWith(".css") ? "text/css; charset=utf-8" : "application/javascript; charset=utf-8", data);
            r.headers.put("Cache-Control", "no-cache");
            return r;
        }

        if (method.equals("GET") && path.equals("/apple-touch-icon.png")) {
            InputStream ii = adapter.openWebAsset("apple-touch-icon.png");
            if (ii == null) return HttpResult.bytes(200, "image/png", new byte[0]);
            byte[] data = NodeUtil.readAllBytes(ii);
            ii.close();
            HttpResult r = HttpResult.bytes(200, "image/png", data);
            r.headers.put("Cache-Control", "public, max-age=86400");
            return r;
        }

        // 浏览器标签页 16px：像素对齐简化版（v1.7.4 视觉审稿定的 C 方案），必须是原图，不能再让浏览器缩一次
        if (method.equals("GET") && (path.equals("/favicon-16.png") || path.equals("/favicon-16@2x.png"))) {
            String asset = path.substring(1);
            InputStream fi = adapter.openWebAsset(asset);
            if (fi == null) return HttpResult.err(404, "INVALID_MESSAGE", "favicon missing");
            byte[] data = NodeUtil.readAllBytes(fi);
            fi.close();
            HttpResult r = HttpResult.bytes(200, "image/png", data);
            r.headers.put("Cache-Control", "public, max-age=86400");
            return r;
        }

        if (method.equals("GET") && path.equals("/api/info")) {
            String ip = engine.getLanIp();
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("url", "http://" + ip + ":" + engine.getPort());
            m.put("service", "file-transfer-assistant");
            m.put("version", NodeUtil.APP_VERSION);
            m.put("ip", ip);
            m.put("port", (long) engine.getPort());
            m.put("node_id", engine.getNodeId());
            m.put("node_name", engine.getNodeName());
            m.put("platform", "android");
            m.put("role", "peer");
            m.put("proto", (long) PeerNodeEngine.PROTO);
            return HttpResult.json(200, m);
        }

        if (method.equals("GET") && path.equals("/api/node/status")) {
            String ip = engine.getLanIp();
            Map<String, Object> info = engine.getGroupInfo(ip, engine.getPort());
            List<Map<String, Object>> plist = new ArrayList<Map<String, Object>>();
            for (PeerNodeEngine.PeerInfo p : engine.activePeerTargets()) plist.add(p.toMap());
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("port", (long) engine.getPort());
            m.put("node_id", engine.getNodeId());
            m.put("node_name", engine.getNodeName());
            m.put("platform", "android");
            m.put("role", "peer");
            m.put("online_count", (long) engine.onlineDeviceCount());
            m.put("pair_code", info.get("pair_code"));
            m.put("invite", info.get("invite"));
            m.put("invite_json", info.get("invite_json"));
            m.put("peers", plist);
            m.put("file_states", engine.getFileStates());
            return HttpResult.json(200, m);
        }

        if (method.equals("GET") && path.equals("/api/history")) {
            long afterSeq = parseLong(query.get("after_seq"), 0L);
            List<Map<String, Object>> all = store.listMessages();
            List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
            for (Map<String, Object> m : all) {
                if (afterSeq > 0 && LdJson.lng(m, "seq", 0L) <= afterSeq) continue;
                Map<String, Object> c = new LinkedHashMap<String, Object>(m);
                if ("image".equals(LdJson.str(c, "type", "")) && (LdJson.lng(c, "nw", 0L) == 0L)) {
                    File f = adapter.localFile(LdJson.str(c, "saved_name", ""));
                    if (f != null && f.isFile()) {
                        int[] wh = NodeUtil.imageDims(f);
                        if (wh[0] > 0) { c.put("nw", (long) wh[0]); c.put("nh", (long) wh[1]); }
                    }
                }
                out.add(c);
            }
            return HttpResult.json(200, out);
        }

        if (method.equals("POST") && path.equals("/api/text")) {
            byte[] bodyBytes = readBodyBytes(in, headers, 16L * 1024L * 1024L);
            Map<String, String> fields = extractFields(headers, bodyBytes);
            String content = fields.get("content");
            if (content == null || content.trim().length() == 0) {
                return HttpResult.json(200, mapOf("status", "empty"));
            }
            Map<String, Object> msg = engine.sendLocalText(content.trim(), fields.get("sender_id"), fields.get("device_name"));
            return HttpResult.json(200, mapOf("status", "ok", "message", msg));
        }

        if (method.equals("POST") && path.equals("/api/upload")) {
            String ct = headers.get("content-type");
            String boundary = extractBoundary(ct);
            if (boundary == null) return HttpResult.err(400, "INVALID_MESSAGE", "missing multipart boundary");
            MpResult mp = parseMultipart(in, headers, boundary, engine.getDataDir());
            try {
                if (mp.file == null || mp.file.tmpFile == null || !mp.file.tmpFile.isFile()) {
                    return HttpResult.err(400, "INVALID_MESSAGE", "missing file field");
                }
                String orig = safeName(mp.file.originalName != null ? mp.file.originalName : "未命名文件");
                String savedName = adapter.saveUploadFile(orig, mp.file.tmpFile);
                File local = adapter.localFile(savedName);
                long size = local != null && local.isFile() ? local.length() : mp.file.size;
                String senderId = mp.fields.containsKey("sender_id") ? mp.fields.get("sender_id") : "";
                String deviceName = mp.fields.get("device_name");
                String clientId = mp.fields.containsKey("client_id") ? mp.fields.get("client_id") : "";
                Map<String, Object> msg = engine.registerUploadedFile(savedName, orig, size, senderId, deviceName, clientId, local);
                return HttpResult.json(200, mapOf("status", "ok", "message", msg));
            } finally {
                for (File f : mp.cleanup) {
                    try { if (f != null && f.exists()) f.delete(); } catch (Exception ignored) { }
                }
            }
        }

        if (method.equals("PUT") && path.equals("/api/raw-upload")) {
            String rawNameHdr = headers.get("x-filename");
            String decodedName;
            try {
                decodedName = rawNameHdr != null ? URLDecoder.decode(rawNameHdr, "UTF-8").trim() : "";
            } catch (Exception e) {
                return HttpResult.err(400, "INVALID_MESSAGE", "invalid X-Filename encoding");
            }
            if (decodedName.length() == 0 || decodedName.equals(".") || decodedName.equals("..") || decodedName.indexOf('\0') >= 0) {
                return HttpResult.err(400, "INVALID_MESSAGE", "missing or invalid X-Filename");
            }
            String normSlashes = decodedName.replace('\\', '/');
            for (String seg : normSlashes.split("/")) {
                if (seg.equals("..")) {
                    return HttpResult.err(400, "INVALID_MESSAGE", "path traversal rejected");
                }
            }
            String orig = safeName(decodedName);
            if (orig.length() == 0 || orig.equals(".") || orig.equals("..")) {
                return HttpResult.err(400, "INVALID_MESSAGE", "invalid filename");
            }
            String clHdr = headers.get("content-length");
            long expectedLen = parseLong(clHdr, -1L);
            if (expectedLen < 0L) {
                return HttpResult.err(400, "INVALID_MESSAGE", "missing or invalid Content-Length");
            }
            String rawSha = headers.get("x-sha256");
            String wantSha = rawSha != null ? rawSha.trim().toLowerCase(Locale.US) : "";
            if (wantSha.length() > 0 && wantSha.length() != 64) {
                return HttpResult.err(400, "INVALID_MESSAGE", "invalid X-Sha256");
            }
            String senderId = "";
            String deviceName = "未知设备";
            String clientId = "";
            try {
                if (headers.get("x-sender-id") != null) senderId = URLDecoder.decode(headers.get("x-sender-id"), "UTF-8").trim();
                if (headers.get("x-device-name") != null) deviceName = URLDecoder.decode(headers.get("x-device-name"), "UTF-8").trim();
                if (headers.get("x-client-id") != null) clientId = URLDecoder.decode(headers.get("x-client-id"), "UTF-8").trim();
            } catch (Exception ignored) { }

            File partFile = new File(engine.getDataDir(), "raw-" + UUID.randomUUID().toString() + ".part");
            FileOutputStream fos = null;
            boolean ok = false;
            try {
                MessageDigest md = MessageDigest.getInstance("SHA-256");
                fos = new FileOutputStream(partFile);
                byte[] buf = new byte[262144];
                long remaining = expectedLen;
                long received = 0L;
                while (remaining > 0L) {
                    int toRead = (int) Math.min(buf.length, remaining);
                    int n = in.read(buf, 0, toRead);
                    if (n < 0) break;
                    fos.write(buf, 0, n);
                    md.update(buf, 0, n);
                    remaining -= n;
                    received += n;
                }
                fos.flush();
                fos.close();
                fos = null;
                if (received != expectedLen) {
                    return HttpResult.err(400, "INVALID_MESSAGE", "incomplete raw upload: " + received + "/" + expectedLen);
                }
                String actualSha = NodeUtil.bytesToHex(md.digest());
                if (wantSha.length() > 0 && !actualSha.equals(wantSha)) {
                    return HttpResult.err(400, "SHA256_MISMATCH", "SHA-256 mismatch");
                }
                String savedName = adapter.saveUploadFile(orig, partFile);
                File local = adapter.localFile(savedName);
                long size = local != null && local.isFile() ? local.length() : received;
                Map<String, Object> msg = engine.registerUploadedFile(savedName, orig, size, senderId, deviceName, clientId, local);
                ok = true;
                return HttpResult.json(200, mapOf("status", "ok", "message", msg));
            } catch (Exception e) {
                return HttpResult.err(500, "INVALID_MESSAGE", "raw upload failed: " + e.getClass().getSimpleName());
            } finally {
                if (fos != null) {
                    try { fos.close(); } catch (Exception ignored) { }
                }
                if (!ok && partFile.exists()) {
                    try { partFile.delete(); } catch (Exception ignored) { }
                }
            }
        }

        if (method.equals("POST") && path.equals("/api/sync/push")) {
            byte[] bb = readBodyBytes(in, headers, 64L * 1024L * 1024L);
            Map<String, Object> body;
            try {
                body = LdJson.parseObj(new String(bb, StandardCharsets.UTF_8));
            } catch (Exception e) {
                return HttpResult.err(400, "INVALID_MESSAGE", "invalid JSON body");
            }
            try {
                return HttpResult.json(200, engine.handlePush(body, remoteIp));
            } catch (IllegalArgumentException iae) {
                return HttpResult.err(400, "INVALID_MESSAGE", "消息格式不合法");
            }
        }

        if (method.equals("POST") && path.equals("/api/sync/pull")) {
            byte[] bb = readBodyBytes(in, headers, 64L * 1024L * 1024L);
            Map<String, Object> body;
            try {
                body = LdJson.parseObj(new String(bb, StandardCharsets.UTF_8));
            } catch (Exception e) {
                return HttpResult.err(400, "INVALID_MESSAGE", "invalid JSON body");
            }
            try {
                return HttpResult.json(200, engine.handlePull(body, remoteIp));
            } catch (IllegalArgumentException iae) {
                return HttpResult.err(400, "INVALID_MESSAGE", "对账协议号不兼容");
            }
        }

        if (method.equals("POST") && path.equals("/api/pair")) {
            if (engine.isPairCoolingDown(remoteIp)) {
                return HttpResult.err(401, "PAIR_INVALID", "尝试次数过多，请稍后再试");
            }
            Map<String, Object> body;
            try {
                body = LdJson.parseObj(new String(readBodyBytes(in, headers, 65536L), StandardCharsets.UTF_8));
            } catch (Exception e) {
                return HttpResult.err(401, "INVALID_TICKET", "请求格式不正确");
            }
            boolean ok = false;
            int failKind = 0; // 1 ticket, 2 code
            String ticket = LdJson.str(body, "ticket", "");
            String code = LdJson.str(body, "code", "");
            if (ticket.length() > 0) {
                failKind = 1;
                ok = engine.verifyTicket(ticket);
            } else if (code.length() > 0) {
                failKind = 2;
                ok = engine.verifyCode(code);
            } else {
                failKind = 1;
                ok = false;
            }
            if (!ok) {
                engine.recordPairFailure(remoteIp);
                if (failKind == 1) return HttpResult.err(401, "INVALID_TICKET", "邀请票据无效或已过期");
                return HttpResult.err(401, "PAIR_INVALID", "配对码错误");
            }
            engine.clearPairFailures(remoteIp);
            HttpResult r = HttpResult.json(200, mapOf("ok", true, "group_key", engine.getGroupKey()));
            r.headers.put("Set-Cookie", "ld_gk=" + engine.getGroupKey() + "; Path=/; HttpOnly; SameSite=Lax");
            return r;
        }

        if (method.equals("POST") && path.startsWith("/api/star/")) {
            String mid = path.substring("/api/star/".length());
            Map<String, Object> cur = store.getMessage(mid);
            if (cur == null) return HttpResult.json(200, mapOf("status", "not_found", "starred", false));
            boolean starred = !LdJson.bool(cur, "starred", false);
            store.setStar(mid, starred);
            Map<String, Object> updated = store.getMessage(mid);
            long starTs = LdJson.lng(updated, "star_ts", System.currentTimeMillis());
            engine.broadcastUi(mapOf("type", "star", "id", mid, "starred", starred, "star_ts", starTs));
            engine.pushStarsToPeers(Collections.singletonList(mapOf("id", mid, "starred", starred, "star_ts", starTs)));
            return HttpResult.json(200, mapOf("status", "ok", "starred", starred, "star_ts", starTs));
        }

        if (method.equals("DELETE") && path.startsWith("/api/message/")) {
            String mid = path.substring("/api/message/".length());
            Map<String, Object> cur = store.getMessage(mid);
            if (cur == null) return HttpResult.json(200, mapOf("status", "not_found"));
            store.deleteBatch(Collections.singletonList(mid));
            engine.broadcastUi(mapOf("type", "delete", "id", mid));
            engine.pushTombsToPeers(Collections.singletonList(mid));
            return HttpResult.json(200, mapOf("status", "ok"));
        }

        if (method.equals("POST") && path.equals("/api/delete_batch")) {
            Map<String, Object> body = LdJson.parseObj(new String(readBodyBytes(in, headers, 16L * 1024L * 1024L), StandardCharsets.UTF_8));
            List<String> ids = new ArrayList<String>();
            for (Object o : LdJson.asArr(body.get("ids"))) if (o instanceof String) ids.add((String) o);
            int n = store.deleteBatch(ids);
            engine.broadcastUi(mapOf("type", "delete_batch", "ids", ids));
            engine.pushTombsToPeers(ids);
            return HttpResult.json(200, mapOf("status", "ok", "deleted", (long) n));
        }

        if (method.equals("DELETE") && path.equals("/api/clear")) {
            List<String> ids = new ArrayList<String>();
            for (Map<String, Object> m : store.listMessages()) ids.add(LdJson.str(m, "id", ""));
            store.clearAll();
            engine.broadcastUi(mapOf("type", "clear"));
            engine.pushTombsToPeers(ids);
            return HttpResult.json(200, mapOf("status", "ok"));
        }

        if (method.equals("GET") && path.equals("/api/file_states")) {
            return HttpResult.json(200, engine.getFileStates());
        }

        if (method.equals("POST") && path.equals("/api/file_fetch")) {
            byte[] bb = readBodyBytes(in, headers, 65536L);
            Map<String, Object> body = new HashMap<String, Object>();
            try { body = LdJson.parseObj(new String(bb, StandardCharsets.UTF_8)); } catch (Exception ignored) { }
            String st = engine.requestManualFetch(LdJson.str(body, "msg_id", ""), LdJson.str(body, "file_id", ""));
            if ("not_found".equals(st)) return HttpResult.json(200, mapOf("ok", false, "state", "not_found"));
            return HttpResult.json(200, mapOf("ok", true, "state", st));
        }

        if (path.equals("/api/background")) {
            if (method.equals("GET")) {
                File bg = engine.getBgFile();
                if (!bg.isFile()) return HttpResult.err(404, "INVALID_MESSAGE", "no background");
                HttpResult r = fileSlice(bg, 0, bg.length(), "image/jpeg", false, null);
                r.headers.put("Cache-Control", "no-store");
                r.headers.put("X-BG-Version", store.getBgV());
                return r;
            }
            if (method.equals("POST")) {
                String boundary = extractBoundary(headers.get("content-type"));
                if (boundary == null) return HttpResult.err(400, "FILE_TOO_LARGE", "缺少 multipart 边界");
                MpResult mp = parseMultipart(in, headers, boundary, engine.getDataDir());
                try {
                    if (mp.file == null || mp.file.size <= 0 || mp.file.size > PeerNodeEngine.BG_MAX_BYTES) {
                        return HttpResult.err(400, "FILE_TOO_LARGE", "背景图片须小于 20MB");
                    }
                    byte[] data = NodeUtil.readAllBytes(new FileInputStream(mp.file.tmpFile));
                    Map<String, Object> res = engine.setLocalBackground(data);
                    res.put("bg_v", store.getBgV());
                    res.put("v", store.getBgV());
                    return HttpResult.json(200, res);
                } catch (IllegalArgumentException iae) {
                    return HttpResult.err(400, "FILE_TOO_LARGE", "背景图片须小于 20MB");
                } finally {
                    for (File f : mp.cleanup) try { if (f != null) f.delete(); } catch (Exception ignored) { }
                }
            }
            if (method.equals("DELETE")) {
                engine.getBgFile().delete();
                String bgv = String.valueOf(System.currentTimeMillis());
                store.setBgV(bgv);
                engine.broadcastUi(mapOf("type", "background", "action", "clear", "v", bgv));
                return HttpResult.json(200, mapOf("status", "ok", "bg_v", bgv, "v", bgv));
            }
        }

        if (method.equals("GET") && path.equals("/api/qrcode")) {
            String text = query.get("data");
            if (text == null || text.length() == 0) {
                text = engine.getGroupInfo(engine.getLanIp(), engine.getPort()).get("invite_json").toString();
            }
            try {
                Map<EncodeHintType, Object> hints = new HashMap<EncodeHintType, Object>();
                hints.put(EncodeHintType.CHARACTER_SET, "UTF-8");
                BitMatrix bm = new QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 260, 260, hints);
                StringBuilder d = new StringBuilder();
                for (int y = 0; y < bm.getHeight(); y++) {
                    int x = 0;
                    while (x < bm.getWidth()) {
                        if (!bm.get(x, y)) { x++; continue; }
                        int x0 = x;
                        while (x < bm.getWidth() && bm.get(x, y)) x++;
                        d.append('M').append(x0).append(' ').append(y).append('h').append(x - x0).append('v').append(1).append('h').append(-(x - x0)).append('z');
                    }
                }
                String svg = "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 " + bm.getWidth() + " " + bm.getHeight()
                        + "\" shape-rendering=\"crispEdges\"><rect width=\"100%\" height=\"100%\" fill=\"#ffffff\"/><path d=\""
                        + d.toString() + "\" fill=\"#000000\"/></svg>";
                return HttpResult.bytes(200, "image/svg+xml", svg.getBytes(StandardCharsets.UTF_8));
            } catch (Exception e) {
                return HttpResult.err(400, "INVALID_MESSAGE", "二维码生成失败");
            }
        }

        if (method.equals("GET") && path.startsWith("/files/")) {
            String rawName = path.substring("/files/".length());
            String name = PeerNodeEngine.safeFileName(rawName);
            if (name.length() == 0 || name.contains("..") || name.indexOf('/') >= 0 || name.indexOf('\\') >= 0) {
                return HttpResult.err(404, "INVALID_MESSAGE", "invalid file name");
            }
            File f = adapter.localFile(name);
            if (f == null || !f.isFile()) f = engine.resolveFileBlocking(name, 0L);
            if (f == null || !f.isFile()) return HttpResult.err(404, "INVALID_MESSAGE", "文件不存在");

            long total = f.length();
            String range = headers.get("range");
            boolean inline = "1".equals(query.get("inline"));
            String downloadName = query.get("name") != null ? query.get("name") : name;
            String mime = guessMime(name);

            if (range != null && range.startsWith("bytes=")) {
                String spec = range.substring(6).trim();
                int comma = spec.indexOf(',');
                if (comma >= 0) spec = spec.substring(0, comma).trim();
                int dash = spec.indexOf('-');
                if (dash < 0 || total <= 0) return range416(total);
                try {
                    long start, end;
                    if (dash == 0) {
                        long suffix = Long.parseLong(spec.substring(1).trim());
                        if (suffix <= 0) return range416(total);
                        start = Math.max(0L, total - suffix);
                        end = total - 1;
                    } else {
                        start = Long.parseLong(spec.substring(0, dash).trim());
                        String endPart = spec.substring(dash + 1).trim();
                        end = endPart.length() == 0 ? total - 1 : Long.parseLong(endPart);
                        if (end >= total) end = total - 1;
                    }
                    if (start < 0 || start >= total || end < start) return range416(total);
                    HttpResult r = fileSlice(f, start, end - start + 1, mime, !inline, downloadName);
                    r.status = 206;
                    r.headers.put("Content-Range", "bytes " + start + "-" + end + "/" + total);
                    return r;
                } catch (NumberFormatException nfe) {
                    return range416(total);
                }
            }
            return fileSlice(f, 0, total, mime, !inline, downloadName);
        }

        return HttpResult.err(404, "INVALID_MESSAGE", "接口不存在");
    }

    private static HttpResult range416(long total) {
        HttpResult r = HttpResult.err(416, "RANGE_NOT_SATISFIABLE", "Range 超出文件大小");
        r.headers.put("Content-Range", "bytes */" + total);
        return r;
    }

    private static HttpResult fileSlice(File f, long offset, long length, String mime, boolean attachment, String downloadName) {
        HttpResult r = new HttpResult();
        r.status = 200;
        r.contentType = mime;
        r.file = f;
        r.offset = offset;
        r.length = length;
        r.headers.put("Accept-Ranges", "bytes");
        r.headers.put("Cache-Control", "no-cache");
        if (attachment && downloadName != null) {
            String safe = PeerNodeEngine.safeFileName(downloadName);
            String ascii = safe.replaceAll("[^\\x20-\\x7E\"\\\\]", "_");
            r.headers.put("Content-Disposition", "attachment; filename=\"" + ascii + "\"; filename*=UTF-8''" + NodeUtil.urlEncode(safe));
        }
        return r;
    }

    private static String guessMime(String name) {
        String n = name.toLowerCase(Locale.US);
        if (n.endsWith(".jpg") || n.endsWith(".jpeg")) return "image/jpeg";
        if (n.endsWith(".png")) return "image/png";
        if (n.endsWith(".gif")) return "image/gif";
        if (n.endsWith(".webp")) return "image/webp";
        if (n.endsWith(".bmp")) return "image/bmp";
        if (n.endsWith(".mp4")) return "video/mp4";
        if (n.endsWith(".webm")) return "video/webm";
        if (n.endsWith(".mov")) return "video/quicktime";
        if (n.endsWith(".mp3")) return "audio/mpeg";
        if (n.endsWith(".apk")) return "application/vnd.android.package-archive";
        if (n.endsWith(".pdf")) return "application/pdf";
        if (n.endsWith(".txt")) return "text/plain; charset=utf-8";
        if (n.endsWith(".json")) return "application/json; charset=utf-8";
        if (n.endsWith(".zip")) return "application/zip";
        return "application/octet-stream";
    }

    // ================= WebSocket 实现 =================
    private void doWebSocket(Socket s, InputStream in, OutputStream out, String key, Map<String, String> headers) {
        WsSession session = null;
        try {
            MessageDigest sha1 = MessageDigest.getInstance("SHA-1");
            String magic = key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
            String accept = NodeUtil.b64Encode(sha1.digest(magic.getBytes(StandardCharsets.US_ASCII)));
            String resp = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + "\r\n\r\n";
            out.write(resp.getBytes(StandardCharsets.US_ASCII));
            out.flush();
            s.setSoTimeout(0);
            session = new WsSession(s, in, out);
            wsSessions.add(session);
            engine.broadcastOnlineDevices();

            ByteArrayOutputStream frag = new ByteArrayOutputStream();
            int fragOp = -1;
            while (running && session.open) {
                int b0 = in.read();
                if (b0 < 0) break;
                int b1 = in.read();
                if (b1 < 0) break;
                boolean fin = (b0 & 0x80) != 0;
                int opcode = b0 & 0x0F;
                boolean masked = (b1 & 0x80) != 0;
                long len = b1 & 0x7F;
                if (len == 126) {
                    byte[] two = readExact(in, 2);
                    if (two == null) break;
                    len = ((two[0] & 0xFFL) << 8) | (two[1] & 0xFFL);
                } else if (len == 127) {
                    byte[] eight = readExact(in, 8);
                    if (eight == null) break;
                    len = 0;
                    for (int i = 0; i < 8; i++) len = (len << 8) | (eight[i] & 0xFFL);
                }
                if (len < 0 || len > 64L * 1024L * 1024L) break;
                byte[] mask = null;
                if (masked) {
                    mask = readExact(in, 4);
                    if (mask == null) break;
                }
                byte[] payload = len == 0 ? new byte[0] : readExact(in, (int) len);
                if (payload == null) break;
                if (masked && mask != null) {
                    for (int i = 0; i < payload.length; i++) payload[i] = (byte) (payload[i] ^ mask[i % 4]);
                }
                if (opcode == 0x8) {
                    session.sendRaw(0x8, new byte[0]);
                    break;
                } else if (opcode == 0x9) {
                    session.sendRaw(0xA, payload);
                    continue;
                } else if (opcode == 0xA) {
                    continue;
                }
                if (opcode == 0x1 || opcode == 0x2) {
                    frag.reset();
                    fragOp = opcode;
                    frag.write(payload, 0, payload.length);
                } else if (opcode == 0x0 && fragOp != -1) {
                    frag.write(payload, 0, payload.length);
                } else {
                    continue;
                }
                if (fin) {
                    if (fragOp == 0x1) {
                        String text = new String(frag.toByteArray(), StandardCharsets.UTF_8);
                        onWsText(session, text);
                    }
                    frag.reset();
                    fragOp = -1;
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (session != null) {
                session.open = false;
                wsSessions.remove(session);
            }
            try { s.close(); } catch (Exception ignored) { }
            engine.broadcastOnlineDevices();
        }
    }

    private void onWsText(WsSession session, String text) {
        try {
            Map<String, Object> data = LdJson.parseObj(text);
            String kind = LdJson.str(data, "type", "");
            if ("register".equals(kind)) {
                session.deviceId = LdJson.str(data, "device_id", "");
                session.deviceName = LdJson.str(data, "device_name", "未知设备");
                session.deviceType = LdJson.str(data, "device_type", "phone");
                engine.broadcastOnlineDevices();
            } else if ("ping".equals(kind)) {
                session.sendText("{\"type\":\"pong\"}");
            } else if ("text".equals(kind)) {
                String content = LdJson.str(data, "content", "").trim();
                if (content.length() > 0) {
                    engine.sendLocalText(content, LdJson.str(data, "sender_id", ""), LdJson.str(data, "device_name", "未知设备"));
                }
            }
        } catch (Exception ignored) {
        }
    }

    private static void writeFrame(OutputStream out, int opcode, byte[] payload) throws IOException {
        out.write(0x80 | (opcode & 0x0F));
        int n = payload.length;
        if (n < 126) {
            out.write(n);
        } else if (n < 65536) {
            out.write(126);
            out.write((n >>> 8) & 0xFF);
            out.write(n & 0xFF);
        } else {
            out.write(127);
            long ln = n;
            for (int i = 7; i >= 0; i--) out.write((int) (ln >>> (i * 8)) & 0xFF);
        }
        out.write(payload);
    }

    // ================= HTTP 读写与 multipart 工具 =================
    private static void writeResult(OutputStream out, HttpResult r, boolean loopback) throws IOException {
        writeResult(out, r, loopback, false);
    }

    private static void writeResult(OutputStream out, HttpResult r, boolean loopback, boolean keepAlive) throws IOException {
        String reason = reasonPhrase(r.status);
        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 ").append(r.status).append(' ').append(reason).append("\r\n");
        head.append("Content-Type: ").append(r.contentType).append("\r\n");
        if (keepAlive) {
            head.append("Connection: keep-alive\r\n");
            head.append("Keep-Alive: timeout=").append(KEEP_ALIVE_TIMEOUT_MS / 1000).append(", max=").append(KEEP_ALIVE_MAX_REQS).append("\r\n");
        } else {
            head.append("Connection: close\r\n");
        }
        head.append("X-Content-Type-Options: nosniff\r\n");
        long bodyLen = r.file != null ? r.length : (r.body != null ? r.body.length : 0);
        head.append("Content-Length: ").append(bodyLen).append("\r\n");
        for (Map.Entry<String, String> e : r.headers.entrySet()) {
            head.append(e.getKey()).append(": ").append(e.getValue()).append("\r\n");
        }
        head.append("\r\n");
        out.write(head.toString().getBytes(StandardCharsets.US_ASCII));
        if (r.file != null) {
            FileInputStream fis = new FileInputStream(r.file);
            try {
                long skipped = 0;
                while (skipped < r.offset) {
                    long s = fis.skip(r.offset - skipped);
                    if (s <= 0) {
                        int b = fis.read();
                        if (b < 0) break;
                        s = 1;
                    }
                    skipped += s;
                }
                byte[] buf = new byte[262144];
                long remaining = r.length;
                while (remaining > 0) {
                    int toRead = (int) Math.min(buf.length, remaining);
                    int n = fis.read(buf, 0, toRead);
                    if (n < 0) break;
                    out.write(buf, 0, n);
                    remaining -= n;
                }
            } finally {
                fis.close();
            }
        } else if (r.body != null && r.body.length > 0) {
            out.write(r.body);
        }
        out.flush();
    }

    private static String reasonPhrase(int code) {
        switch (code) {
            case 200: return "OK";
            case 206: return "Partial Content";
            case 400: return "Bad Request";
            case 401: return "Unauthorized";
            case 404: return "Not Found";
            case 413: return "Payload Too Large";
            case 416: return "Range Not Satisfiable";
            case 500: return "Internal Server Error";
            default: return "OK";
        }
    }

    private static String readLine(InputStream in, int maxLen) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream(128);
        int b;
        while ((b = in.read()) != -1) {
            if (b == '\n') {
                byte[] arr = buf.toByteArray();
                int len = arr.length;
                if (len > 0 && arr[len - 1] == '\r') len--;
                return new String(arr, 0, len, StandardCharsets.ISO_8859_1);
            }
            buf.write(b);
            if (buf.size() > maxLen) throw new IOException("line too long");
        }
        if (buf.size() == 0) return null;
        byte[] arr = buf.toByteArray();
        int len = arr.length;
        if (len > 0 && arr[len - 1] == '\r') len--;
        return new String(arr, 0, len, StandardCharsets.ISO_8859_1);
    }

    private static Map<String, String> readHeaders(InputStream in) throws IOException {
        Map<String, String> map = new LinkedHashMap<String, String>();
        int total = 0;
        for (int count = 0; count < 128; count++) {
            String line = readLine(in, 32768);
            if (line == null || line.length() == 0) break;
            total += line.length();
            if (total > 131072) throw new IOException("headers too large");
            int colon = line.indexOf(':');
            if (colon <= 0) continue;
            String k = line.substring(0, colon).trim().toLowerCase(Locale.US);
            String v = line.substring(colon + 1).trim();
            if (map.containsKey(k) && k.equals("cookie")) map.put(k, map.get(k) + "; " + v);
            else map.put(k, v);
        }
        return map;
    }

    private static byte[] readExact(InputStream in, int n) throws IOException {
        byte[] out = new byte[n];
        int off = 0;
        while (off < n) {
            int r = in.read(out, off, n - off);
            if (r < 0) return null;
            off += r;
        }
        return out;
    }

    private static byte[] readBodyBytes(InputStream in, Map<String, String> headers, long maxBytes) throws IOException {
        String te = headers.get("transfer-encoding");
        if (te != null && te.toLowerCase(Locale.US).contains("chunked")) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            while (true) {
                String line = readLine(in, 1024);
                if (line == null) break;
                int semi = line.indexOf(';');
                if (semi >= 0) line = line.substring(0, semi).trim();
                int size;
                try { size = Integer.parseInt(line.trim(), 16); } catch (Exception e) { throw new IOException("bad chunk size"); }
                if (size == 0) { readLine(in, 1024); break; }
                if (out.size() + size > maxBytes) throw new IOException("body too large");
                byte[] chunk = readExact(in, size);
                if (chunk == null) throw new IOException("EOF in chunk");
                out.write(chunk, 0, size);
                in.read(); in.read(); // trailing CRLF
            }
            return out.toByteArray();
        }
        long cl = parseLong(headers.get("content-length"), 0L);
        if (cl <= 0) return new byte[0];
        if (cl > maxBytes) throw new IOException("body exceeds limit");
        byte[] data = readExact(in, (int) cl);
        if (data == null) throw new IOException("incomplete request body");
        return data;
    }

    private static String extractBoundary(String contentType) {
        if (contentType == null) return null;
        String[] parts = contentType.split(";");
        for (String p : parts) {
            String t = p.trim();
            if (t.toLowerCase(Locale.US).startsWith("boundary=")) {
                String b = t.substring(9).trim();
                if (b.startsWith("\"") && b.endsWith("\"") && b.length() >= 2) b = b.substring(1, b.length() - 1);
                return b;
            }
        }
        return null;
    }

    private static MpResult parseMultipart(RewindInputStream in, Map<String, String> headers, String boundary, File tmpDir) throws IOException {
        MpResult res = new MpResult();
        byte[] marker = ("--" + boundary).getBytes(StandardCharsets.US_ASCII);
        byte[] delim = ("\r\n--" + boundary).getBytes(StandardCharsets.US_ASCII);
        // Read preamble until first boundary line
        boolean foundStart = false;
        for (int i = 0; i < 1000; i++) {
            String line = readLine(in, 32768);
            if (line == null) break;
            byte[] lb = line.getBytes(StandardCharsets.ISO_8859_1);
            if (lb.length >= marker.length && startsWith(lb, marker)) {
                foundStart = true;
                if (line.startsWith("--" + boundary + "--")) return res;
                break;
            }
        }
        if (!foundStart) throw new IOException("multipart start boundary not found");

        while (true) {
            // Headers of current part (delimiter's CRLF already consumed)
            Map<String, String> partHeaders = readHeaders(in);
            String disp = partHeaders.get("content-disposition");
            if (disp == null) throw new IOException("multipart part missing Content-Disposition");
            String name = dispParam(disp, "name");
            String filename = dispParam(disp, "filename");
            if (filename != null) {
                File tmp = new File(tmpDir, "mp_upload_" + UUID.randomUUID().toString().replace("-", "") + ".part");
                FileOutputStream fos = new FileOutputStream(tmp);
                long written;
                try {
                    written = copyUntilBoundary(in, delim, fos);
                } finally {
                    fos.close();
                }
                MpFilePart mp = new MpFilePart();
                mp.tmpFile = tmp;
                mp.originalName = filename;
                mp.size = written;
                res.file = mp;
                res.cleanup.add(tmp);
            } else {
                ByteArrayOutputStream bos = new ByteArrayOutputStream(1024);
                copyUntilBoundary(in, delim, bos);
                String val = new String(bos.toByteArray(), StandardCharsets.UTF_8);
                if (name != null) res.fields.put(name, val);
            }
            int c1 = in.read(), c2 = in.read();
            if (c1 == '-' && c2 == '-') {
                readLine(in, 32768); // optional trailing CRLF
                break;
            } else if (c1 == '\r' && c2 == '\n') {
                continue; // next part headers begin immediately
            } else {
                break;
            }
        }
        return res;
    }

    private static boolean startsWith(byte[] arr, byte[] prefix) {
        if (arr.length < prefix.length) return false;
        for (int i = 0; i < prefix.length; i++) if (arr[i] != prefix[i]) return false;
        return true;
    }

    private static String dispParam(String disp, String key) {
        String[] segs = disp.split(";");
        for (String s : segs) {
            String t = s.trim();
            String pfx = key + "=";
            if (t.toLowerCase(Locale.US).startsWith(pfx.toLowerCase(Locale.US))) {
                String v = t.substring(pfx.length()).trim();
            if (v.startsWith("\"") && v.endsWith("\"") && v.length() >= 2) v = v.substring(1, v.length() - 1);
                if (key.equals("filename") || key.equals("filename*")) {
                    // Browser multipart sends raw UTF-8 bytes in filename header (decoded as latin1 by readLine).
                    try {
                        byte[] raw = v.getBytes(StandardCharsets.ISO_8859_1);
                        String utf = new String(raw, StandardCharsets.UTF_8);
                        if (!utf.contains("\uFFFD")) v = utf;
                    } catch (Exception ignored) { }
                }
                return v;
            }
        }
        return null;
    }

    /** Stream bytes until CRLF--boundary is reached; consume the delimiter and return byte count written. */
    private static long copyUntilBoundary(RewindInputStream in, byte[] delim, OutputStream sink) throws IOException {
        byte[] carry = new byte[delim.length + 262144];
        int clen = 0;
        long total = 0L;
        while (true) {
            if (clen >= delim.length) {
                int idx = indexOf(carry, clen, delim);
                if (idx >= 0) {
                    sink.write(carry, 0, idx);
                    total += idx;
                    int consumedEnd = idx + delim.length;
                    int remain = clen - consumedEnd;
                    if (remain > 0) in.unread(carry, consumedEnd, remain);
                    sink.flush();
                    return total;
                }
                int safe = clen - delim.length + 1;
                sink.write(carry, 0, safe);
                total += safe;
                System.arraycopy(carry, safe, carry, 0, clen - safe);
                clen -= safe;
            }
            int n = in.read(carry, clen, 262144);
            if (n < 0) throw new IOException("unexpected EOF before multipart boundary");
            clen += n;
        }
    }

    private static int indexOf(byte[] hay, int hlen, byte[] needle) {
        int nlen = needle.length;
        int max = hlen - nlen;
        for (int i = 0; i <= max; i++) {
            if (hay[i] == needle[0] && hay[i + nlen - 1] == needle[nlen - 1]) {
                int j = 1;
                for (; j < nlen - 1; j++) if (hay[i + j] != needle[j]) break;
                if (j >= nlen - 1) return i;
            }
        }
        return -1;
    }

    private static Map<String, String> extractFields(Map<String, String> headers, byte[] body) {
        Map<String, String> out = new HashMap<String, String>();
        String ct = headers.get("content-type");
        String text = new String(body, StandardCharsets.UTF_8);
        if (ct != null && ct.toLowerCase(Locale.US).contains("application/json")) {
            try {
                Map<String, Object> m = LdJson.parseObj(text);
                for (Map.Entry<String, Object> e : m.entrySet()) {
                    if (e.getValue() != null) out.put(e.getKey(), String.valueOf(e.getValue()));
                }
            } catch (Exception ignored) { }
            return out;
        }
        return parseFormEncoded(text);
    }

    private static Map<String, String> parseFormEncoded(String s) {
        Map<String, String> out = new LinkedHashMap<String, String>();
        if (s == null || s.length() == 0) return out;
        String[] pairs = s.split("&");
        for (String p : pairs) {
            if (p.length() == 0) continue;
            int eq = p.indexOf('=');
            if (eq >= 0) out.put(NodeUtil.urlDecode(p.substring(0, eq)), NodeUtil.urlDecode(p.substring(eq + 1)));
            else out.put(NodeUtil.urlDecode(p), "");
        }
        return out;
    }

    private static String decodePath(String raw) {
        // Preserve literal '+' in path segments while decoding percent-escapes
        return NodeUtil.urlDecode(raw.replace("+", "%2B"));
    }

    private static long parseLong(String s, long def) {
        if (s == null) return def;
        try { return Long.parseLong(s.trim()); } catch (Exception e) { return def; }
    }

    private static String safeName(String name) {
        String n = PeerNodeEngine.safeFileName(name == null ? "未命名文件" : name);
        return n.length() == 0 ? "未命名文件" : n;
    }

    private static Map<String, Object> mapOf(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        for (int i = 0; i + 1 < kv.length; i += 2) m.put(String.valueOf(kv[i]), kv[i + 1]);
        return m;
    }
}
