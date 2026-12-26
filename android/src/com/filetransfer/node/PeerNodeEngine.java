package com.filetransfer.node;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Pure-Java peer node engine (Android node core, no android.* imports).
 * Combines PeerStore + PeerHttpServer + group-key trust + push/pull anti-entropy + UDP discovery + file fetch.
 */
public class PeerNodeEngine {
    public static final int PROTO = 1;
    public static final int SYNC_HTTP_TIMEOUT_MS = 5000;       // RISK-01
    public static final long PEER_HEARTBEAT_TTL_MS = 10000L;   // RISK-02
    public static final long BEACON_INTERVAL_MS = 2000L;
    public static final int FILE_DOWNLOAD_MAX_RETRIES = 3;     // RISK-03
    public static final long WAITING_PEER_RETRY_MS = 20000L;   // RISK-04
    public static final int SYNC_PULL_BATCH_MAX = 500;         // RISK-05
    public static final long PAIR_FAIL_COOLDOWN_MS = 30000L;   // RISK-06
    public static final int PAIR_FAIL_MAX_ATTEMPTS = 5;        // RISK-07
    public static final long PAIR_TICKET_TTL_MS = 300000L;     // RISK-08
    public static final int DEFAULT_UDP_PORT = 53318;
    public static final String PEER_DISCOVERY_PREFIX = "LDPEER1";
    public static final long BG_MAX_BYTES = 20L * 1024L * 1024L;

    public static final class PeerInfo {
        public String nodeId;
        public volatile String host;
        public volatile int port;
        public String name;
        public String platform;
        public volatile long lastSeenMs;

        public String addrKey() { return host + ":" + port; }

        public Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("id", nodeId == null ? "" : nodeId);
            m.put("name", name == null ? "" : name);
            m.put("ip", host);
            m.put("port", (long) port);
            m.put("platform", platform == null ? "android" : platform);
            return m;
        }
    }

    private final File dataDir;
    private final NodeFileAdapter adapter;
    private final PeerStore store;
    private final File configFile;
    private final File bgFile;
    private String groupKey;
    private final String nodeId;
    private String nodeName;
    private final Map<String, Long> tickets = new LinkedHashMap<String, Long>();
    private final Map<String, Long> codes = new LinkedHashMap<String, Long>();
    private final List<String> seeds = new ArrayList<String>();

    private volatile PeerHttpServer httpServer;
    private volatile int boundPort = 0;
    private volatile boolean running = false;
    private volatile boolean udpEnabled = true;
    private volatile int udpPort = DEFAULT_UDP_PORT;
    private DatagramSocket udpSocket;
    private Thread udpRecvThread;

    private final Map<String, PeerInfo> peers = new ConcurrentHashMap<String, PeerInfo>();
    private final Map<String, long[]> pairFails = new ConcurrentHashMap<String, long[]>();
    private final Set<String> pullInFlight = Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());
    private final Set<String> fileInFlight = Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());
    private final Map<String, Integer> downloadFailures = new ConcurrentHashMap<String, Integer>();
    private final Map<String, String> fileStates = new ConcurrentHashMap<String, String>();

    private ExecutorService netExecutor;
    private ExecutorService fileExecutor;
    private ScheduledExecutorService scheduler;

    public PeerNodeEngine(File dataDir, NodeFileAdapter adapter, String groupKey, String nodeName) {
        this.dataDir = dataDir;
        if (!dataDir.isDirectory()) dataDir.mkdirs();
        this.adapter = adapter;
        this.configFile = new File(dataDir, "node_config.json");
        this.bgFile = new File(dataDir, "chat_bg.jpg");

        String nid = null, gk = null, nn = nodeName;
        synchronized (tickets) {
            if (configFile.isFile()) {
                try {
                    Map<String, Object> c = LdJson.parseObj(NodeUtil.readUtf8(configFile));
                    nid = LdJson.str(c, "node_id", null);
                    gk = LdJson.str(c, "group_key", null);
                    if (nn == null) nn = LdJson.str(c, "node_name", null);
                    Object tm = c.get("tickets");
                    if (tm instanceof Map) {
                        for (Map.Entry<String, Object> e : LdJson.asObj(tm).entrySet()) {
                            if (e.getValue() instanceof Number) tickets.put(e.getKey(), ((Number) e.getValue()).longValue());
                        }
                    }
                    Object cm = c.get("codes");
                    if (cm instanceof Map) {
                        for (Map.Entry<String, Object> e : LdJson.asObj(cm).entrySet()) {
                            if (e.getValue() instanceof Number) codes.put(e.getKey(), ((Number) e.getValue()).longValue());
                        }
                    }
                    for (Object s : LdJson.asArr(c.get("seeds"))) {
                        if (s instanceof String) seeds.add((String) s);
                    }
                } catch (Exception ignored) {
                }
            }
            if (nid == null || nid.length() < 16) nid = NodeUtil.randomHex(16);
            if (groupKey != null && groupKey.length() >= 16) gk = groupKey;
            if (gk == null || gk.length() < 16) gk = NodeUtil.randomHex(24);
            if (nn == null || nn.trim().length() == 0) nn = "安卓设备";
            this.nodeId = nid;
            this.groupKey = gk;
            this.nodeName = nn;
            saveConfigLocked();
        }

        this.store = new PeerStore(dataDir, this.nodeId);
        this.store.load();
    }

    private void saveConfigLocked() {
        Map<String, Object> c = new LinkedHashMap<String, Object>();
        c.put("node_id", nodeId);
        c.put("group_key", groupKey);
        c.put("node_name", nodeName);
        c.put("tickets", new LinkedHashMap<String, Long>(tickets));
        c.put("codes", new LinkedHashMap<String, Long>(codes));
        c.put("seeds", new ArrayList<String>(seeds));
        try {
            NodeUtil.writeAtomic(configFile, LdJson.stringify(c).getBytes(StandardCharsets.UTF_8), false);
        } catch (IOException ignored) {
        }
    }

    public PeerStore getStore() { return store; }
    public NodeFileAdapter getAdapter() { return adapter; }
    public String getGroupKey() { return groupKey; }
    public String getNodeId() { return nodeId; }
    public String getNodeName() { return nodeName; }
    public String getPlatform() { return "android"; }
    public File getDataDir() { return dataDir; }
    public File getBgFile() { return bgFile; }

    public int getPort() {
        PeerHttpServer s = httpServer;
        return s != null ? s.getPort() : boundPort;
    }

    public void setDiscoveryConfig(boolean enabled, int port) {
        this.udpEnabled = enabled;
        if (port > 0) this.udpPort = port;
    }

    public synchronized int start(int preferredPort) throws IOException {
        return start(preferredPort, "0.0.0.0");
    }

    public synchronized int start(int preferredPort, String bindHost) throws IOException {
        if (running) return getPort();
        PeerHttpServer hs = new PeerHttpServer(preferredPort, bindHost, this);
        hs.start();
        this.httpServer = hs;
        this.boundPort = hs.getPort();
        running = true;
        netExecutor = Executors.newCachedThreadPool(daemonFactory("ld-net"));
        fileExecutor = Executors.newSingleThreadExecutor(daemonFactory("ld-file-dl"));
        scheduler = Executors.newScheduledThreadPool(2, daemonFactory("ld-sched"));

        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override public void run() { safeTickReconcile(); }
        }, 3, 15, TimeUnit.SECONDS);
        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override public void run() { safeBeaconTick(); }
        }, 1, BEACON_INTERVAL_MS, TimeUnit.MILLISECONDS);

        if (udpEnabled) startUdp();
        return boundPort;
    }

    public synchronized void stop() {
        running = false;
        try { if (udpSocket != null) udpSocket.close(); } catch (Exception ignored) { }
        try { if (httpServer != null) httpServer.stop(); } catch (Exception ignored) { }
        if (scheduler != null) scheduler.shutdownNow();
        if (netExecutor != null) netExecutor.shutdownNow();
        if (fileExecutor != null) fileExecutor.shutdownNow();
        httpServer = null;
    }

    private static ThreadFactory daemonFactory(final String prefix) {
        return new ThreadFactory() {
            private int n = 0;
            @Override public synchronized Thread newThread(Runnable r) {
                Thread t = new Thread(r, prefix + "-" + (++n));
                t.setDaemon(true);
                return t;
            }
        };
    }

    // ================= 配对、邀请与群组密钥 =================
    public boolean isGroupKeyValid(String k) {
        return NodeUtil.constTimeEquals(groupKey, k);
    }

    public Map<String, Object> createInvite(String ip, int port) {
        synchronized (tickets) {
            pruneExpiredTicketsLocked();
            String ticket = NodeUtil.randomHex(16);
            String code = String.format("%06d", (int) (Math.floor(Math.random() * 1000000)));
            for (int i = 0; i < 50 && codes.containsKey(code); i++) {
                code = String.format("%06d", (int) (Math.floor(Math.random() * 1000000)));
            }
            long exp = System.currentTimeMillis() + PAIR_TICKET_TTL_MS;
            tickets.put(ticket, exp);
            codes.put(code, exp);
            saveConfigLocked();

            Map<String, Object> inv = new LinkedHashMap<String, Object>();
            inv.put("v", 1L);
            inv.put("app", "linkdrop");
            inv.put("type", "invite");
            inv.put("gk", groupKey);
            inv.put("ip", ip);
            inv.put("port", (long) port);
            inv.put("ticket", ticket);
            inv.put("code", code);
            inv.put("node", nodeName);
            return inv;
        }
    }

    private void pruneExpiredTicketsLocked() {
        long now = System.currentTimeMillis();
        List<String> kill = new ArrayList<String>();
        for (Map.Entry<String, Long> e : tickets.entrySet()) if (e.getValue() <= now) kill.add(e.getKey());
        for (String k : kill) tickets.remove(k);
        kill.clear();
        for (Map.Entry<String, Long> e : codes.entrySet()) if (e.getValue() <= now) kill.add(e.getKey());
        for (String k : kill) codes.remove(k);
    }

    public Map<String, Object> getGroupInfo(String ip, int port) {
        Map<String, Object> inv = createInvite(ip, port);
        Map<String, Object> info = new LinkedHashMap<String, Object>();
        info.put("group_key", groupKey);
        info.put("node_id", nodeId);
        info.put("node_name", nodeName);
        info.put("invite", inv);
        info.put("invite_json", LdJson.stringify(inv));
        info.put("pair_code", LdJson.str(inv, "code", ""));
        info.put("online_count", (long) onlineDeviceCount());
        return info;
    }

    public boolean verifyTicket(String t) {
        if (t == null || t.length() == 0) return false;
        synchronized (tickets) {
            pruneExpiredTicketsLocked();
            for (Map.Entry<String, Long> e : tickets.entrySet()) {
                if (e.getValue() > System.currentTimeMillis() && NodeUtil.constTimeEquals(e.getKey(), t)) return true;
            }
            return false;
        }
    }

    public boolean verifyCode(String c) {
        if (c == null || !c.matches("[0-9]{6}")) return false;
        synchronized (tickets) {
            pruneExpiredTicketsLocked();
            for (Map.Entry<String, Long> e : codes.entrySet()) {
                if (e.getValue() > System.currentTimeMillis() && NodeUtil.constTimeEquals(e.getKey(), c)) return true;
            }
            return false;
        }
    }

    public boolean isPairCoolingDown(String ip) {
        long[] st = pairFails.get(ip == null ? "unknown" : ip);
        if (st == null) return false;
        synchronized (st) {
            return st[1] > System.currentTimeMillis();
        }
    }

    public void recordPairFailure(String ip) {
        String k = ip == null ? "unknown" : ip;
        synchronized (pairFails) {
            long[] st = pairFails.get(k);
            if (st == null) {
                st = new long[]{0L, 0L};
                pairFails.put(k, st);
            }
            long now = System.currentTimeMillis();
            if (st[1] > now) return;
            st[0] += 1;
            if (st[0] >= PAIR_FAIL_MAX_ATTEMPTS) {
                st[1] = now + PAIR_FAIL_COOLDOWN_MS;
                st[0] = 0L;
            }
        }
    }

    public void clearPairFailures(String ip) {
        pairFails.remove(ip == null ? "unknown" : ip);
    }

    public synchronized String rotateGroupKey() {
        groupKey = NodeUtil.randomHex(24);
        synchronized (tickets) {
            tickets.clear();
            codes.clear();
            saveConfigLocked();
        }
        peers.clear();
        return groupKey;
    }

    /** Join circle using invite map (contains gk/ip/port/ticket). Returns "ok" or Chinese error message. */
    public String joinByInvite(Map<String, Object> inv) {
        if (inv == null) return "邀请内容为空";
        // Support compact JSON string or LDGROUP| wrapped JSON handled by caller.
        String host = LdJson.str(inv, "ip", "").trim();
        long portL = LdJson.lng(inv, "port", 0L);
        String gk = LdJson.str(inv, "gk", "");
        String ticket = LdJson.str(inv, "ticket", "");
        if (host.length() == 0 || portL < 1 || portL > 65535) return "邀请里缺少有效的 IP 或端口";

        if (gk.length() >= 16) {
            synchronized (tickets) {
                groupKey = gk;
                tickets.clear();
                codes.clear();
                saveConfigLocked();
            }
        } else if (ticket.length() > 0) {
            HttpResp r = postJson("http://" + host + ":" + portL + "/api/pair", LdJson.stringify(mapOf("ticket", ticket)), null);
            if (r.code != 200) return "对方拒绝配对（票据可能已过期），请重新扫码";
            String newGk = LdJson.str(LdJson.asObj(LdJson.parse(r.body)), "group_key", "");
            if (newGk.length() < 16) return "配对响应缺少群组密钥";
            synchronized (tickets) {
                groupKey = newGk;
                tickets.clear();
                codes.clear();
                saveConfigLocked();
            }
        } else {
            return "邀请内容缺少密钥或票据";
        }
        peers.clear();
        addSeed(host, (int) portL);
        // Initial pull + push sync with inviter so both sides converge immediately.
        PeerInfo target = new PeerInfo();
        target.host = host;
        target.port = (int) portL;
        target.lastSeenMs = System.currentTimeMillis();
        try {
            pullAndPushWithPeer(target);
        } catch (Exception ignored) {
        }
        return "ok";
    }

    public String joinByCode(String host, int port, String code) {
        HttpResp r = postJson("http://" + host + ":" + port + "/api/pair", LdJson.stringify(mapOf("code", code)), null);
        if (r.code != 200) {
            try {
                Map<String, Object> m = LdJson.parseObj(r.body);
                String c = LdJson.str(m, "code", "");
                if ("PAIR_INVALID".equals(c) && isPairMessageCooldown(r.body)) return "尝试次数过多，请稍后再试";
            } catch (Exception ignored) { }
            return "配对失败，请核对配对码";
        }
        Map<String, Object> body = LdJson.parseObj(r.body);
        String gk = LdJson.str(body, "group_key", "");
        if (gk.length() < 16) return "配对失败，请重试";
        synchronized (tickets) {
            groupKey = gk;
            tickets.clear();
            codes.clear();
            saveConfigLocked();
        }
        peers.clear();
        addSeed(host, port);
        PeerInfo target = new PeerInfo();
        target.host = host;
        target.port = port;
        target.lastSeenMs = System.currentTimeMillis();
        try { pullAndPushWithPeer(target); } catch (Exception ignored) { }
        return "ok";
    }

    private static boolean isPairMessageCooldown(String body) {
        return body != null && (body.contains("稍后再试") || body.contains("冷却"));
    }

    public void addSeed(String host, int port) {
        String item = host + ":" + port;
        synchronized (seeds) {
            if (!seeds.contains(item)) {
                seeds.add(item);
                synchronized (tickets) { saveConfigLocked(); }
            }
        }
        PeerInfo p = new PeerInfo();
        p.host = host;
        p.port = port;
        p.name = host + ":" + port;
        p.platform = "android";
        p.lastSeenMs = System.currentTimeMillis();
        registerPeer(p);
    }

    // ================= 对等节点表 =================
    public void registerPeer(PeerInfo p) {
        if (p == null || p.host == null || p.host.length() == 0 || p.port <= 0) return;
        if (isSelfAddress(p.host, p.port) || (p.nodeId != null && p.nodeId.equals(nodeId))) return;
        if (p.lastSeenMs <= 0) p.lastSeenMs = System.currentTimeMillis();
        String key = (p.nodeId != null && p.nodeId.length() > 0) ? "id:" + p.nodeId : "addr:" + p.addrKey();
        peers.put(key, p);
    }

    public boolean isSelfAddress(String host, int port) {
        int lp = getPort();
        return lp > 0 && port == lp && (host.equals("127.0.0.1") || host.equals("localhost") || host.equals("::1") || isLocalHostIp(host));
    }

    private static boolean isLocalHostIp(String host) {
        try {
            InetAddress addr = InetAddress.getByName(host);
            return addr.isAnyLocalAddress() || addr.isLoopbackAddress();
        } catch (Exception e) {
            return false;
        }
    }

    public List<PeerInfo> activePeerTargets() {
        Map<String, PeerInfo> byAddr = new LinkedHashMap<String, PeerInfo>();
        long now = System.currentTimeMillis();
        for (PeerInfo p : peers.values()) {
            if (isSelfAddress(p.host, p.port)) continue;
            if (p.lastSeenMs > 0 && now - p.lastSeenMs > PEER_HEARTBEAT_TTL_MS * 6) continue;
            byAddr.put(p.addrKey(), p);
        }
        for (String s : new ArrayList<String>(seeds)) {
            int idx = s.lastIndexOf(':');
            if (idx > 0) {
                try {
                    String h = s.substring(0, idx);
                    int pt = Integer.parseInt(s.substring(idx + 1));
                    if (isSelfAddress(h, pt)) continue;
                    if (!byAddr.containsKey(s)) {
                        PeerInfo p = new PeerInfo();
                        p.host = h; p.port = pt; p.name = h; p.platform = "android";
                        byAddr.put(s, p);
                    }
                } catch (NumberFormatException ignored) { }
            }
        }
        return new ArrayList<PeerInfo>(byAddr.values());
    }

    public List<PeerInfo> onlinePeersSnapshot() {
        long now = System.currentTimeMillis();
        List<PeerInfo> list = new ArrayList<PeerInfo>();
        for (PeerInfo p : peers.values()) {
            if (p.lastSeenMs > 0 && now - p.lastSeenMs <= PEER_HEARTBEAT_TTL_MS) list.add(p);
        }
        return list;
    }

    public int onlineDeviceCount() {
        return 1 + onlinePeersSnapshot().size();
    }

    public List<Map<String, Object>> buildOnlineDevices() {
        List<Map<String, Object>> list = new ArrayList<Map<String, Object>>();
        Map<String, Object> self = new LinkedHashMap<String, Object>();
        String browserId = httpServer != null ? httpServer.firstBrowserSenderId() : null;
        self.put("device_id", browserId != null ? browserId : nodeId);
        self.put("device_name", nodeName);
        self.put("device_type", "phone");
        self.put("ip", "127.0.0.1");
        self.put("node_id", nodeId);
        list.add(self);
        for (PeerInfo p : onlinePeersSnapshot()) {
            Map<String, Object> m = new LinkedHashMap<String, Object>();
            m.put("device_id", "node:" + (p.nodeId != null ? p.nodeId : p.addrKey()));
            m.put("device_name", p.name != null && p.name.length() > 0 ? p.name : "附近设备");
            m.put("device_type", "windows".equals(p.platform) ? "desktop" : "phone");
            m.put("ip", p.host);
            m.put("node_id", p.nodeId != null ? p.nodeId : "");
            list.add(m);
        }
        return list;
    }

    public void broadcastOnlineDevices() {
        Map<String, Object> msg = new LinkedHashMap<String, Object>();
        msg.put("type", "online_devices");
        msg.put("devices", buildOnlineDevices());
        broadcastUi(msg);
    }

    public void broadcastUi(Object obj) {
        PeerHttpServer s = httpServer;
        if (s != null) s.broadcastText(LdJson.stringify(obj));
    }

    // ================= 本机发送与合并 =================
    public Map<String, Object> sendLocalText(String content, String senderId, String deviceName) {
        Map<String, Object> fields = new LinkedHashMap<String, Object>();
        fields.put("type", "text");
        fields.put("content", content);
        fields.put("sender_id", senderId == null ? "" : senderId);
        fields.put("device_name", deviceName == null || deviceName.length() == 0 ? nodeName : deviceName);
        fields.put("origin_id", nodeId);
        Map<String, Object> msg = store.createLocalMessage(fields);
        broadcastUi(msg);
        final Map<String, Object> copy = msg;
        enqueueNetTask(new Runnable() {
            @Override public void run() { pushDeltaToAllPeers(Collections.singletonList(copy), new ArrayList<String>(), new ArrayList<Map<String, Object>>()); }
        });
        return msg;
    }

    public Map<String, Object> registerUploadedFile(String savedName, String originalName, long size, String senderId,
                                                    String deviceName, String clientId, File localFile) {
        String ext = "";
        int dot = originalName.lastIndexOf('.');
        if (dot >= 0) ext = originalName.substring(dot).toLowerCase();
        boolean isImage = Arrays.asList(".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp").contains(ext);
        String fileId = NodeUtil.randomHex(16);
        Map<String, Object> fields = new LinkedHashMap<String, Object>();
        fields.put("type", isImage ? "image" : "file");
        fields.put("sender_id", senderId == null ? "" : senderId);
        fields.put("device_name", deviceName == null || deviceName.length() == 0 ? nodeName : deviceName);
        fields.put("client_id", clientId != null && clientId.length() > 80 ? clientId.substring(0, 80) : (clientId == null ? "" : clientId));
        fields.put("filename", originalName);
        fields.put("saved_name", savedName);
        fields.put("size", size);
        fields.put("file_id", fileId);
        fields.put("origin_id", nodeId);
        if (localFile != null && localFile.isFile()) {
            fields.put("rel_path", localFile.getName());
            if (isImage) {
                int[] wh = NodeUtil.imageDims(localFile);
                if (wh[0] > 0 && wh[1] > 0) { fields.put("nw", (long) wh[0]); fields.put("nh", (long) wh[1]); }
            }
        }
        Map<String, Object> msg = store.createLocalMessage(fields);
        store.putFileRecord(fileId, localFile != null ? localFile.getAbsolutePath() : "", size, "local_ready");
        fileStates.put(fileId, "local_ready");
        broadcastUi(msg);
        final Map<String, Object> copy = msg;
        enqueueNetTask(new Runnable() {
            @Override public void run() { pushDeltaToAllPeers(Collections.singletonList(copy), new ArrayList<String>(), new ArrayList<Map<String, Object>>()); }
        });
        return msg;
    }

    public Map<String, Object> handlePush(Map<String, Object> body, String remoteHost) {
        long proto = LdJson.lng(body, "proto", 1L);
        if (proto != PROTO) throw new IllegalArgumentException("INVALID_MESSAGE");
        List<Map<String, Object>> msgs = toMapList(body.get("msgs"));
        List<String> tombs = toStringList(body.get("tombstones"));
        List<Map<String, Object>> stars = toMapList(body.get("stars"));
        PeerStore.validateMessagesOrThrow(msgs);
        PeerStore.MergeResult res = store.mergeBatch(msgs, tombs, stars);
        applyMergedSideEffects(res, body, remoteHost);
        Map<String, Object> out = new LinkedHashMap<String, Object>();
        out.put("ok", true);
        out.put("added", (long) res.added);
        return out;
    }

    private void applyMergedSideEffects(PeerStore.MergeResult res, Map<String, Object> meta, String remoteHost) {
        if (!res.addedMsgs.isEmpty()) {
            for (Map<String, Object> m : res.addedMsgs) broadcastUi(m);
            scheduleAutoFetchForFiles(res.addedMsgs);
        }
        if (!res.newTombs.isEmpty()) {
            Map<String, Object> d = new LinkedHashMap<String, Object>();
            d.put("type", "delete_batch");
            d.put("ids", res.newTombs);
            broadcastUi(d);
        }
        for (Map<String, Object> u : res.updatedMsgs) {
            Map<String, Object> s = new LinkedHashMap<String, Object>();
            s.put("type", "star");
            s.put("id", LdJson.str(u, "id", ""));
            s.put("starred", LdJson.bool(u, "starred", false));
            s.put("star_ts", LdJson.lng(u, "star_ts", 0L));
            broadcastUi(s);
        }
        if (meta != null) {
            Object fromObj = meta.get("from");
            if (fromObj instanceof Map) {
                Map<String, Object> from = LdJson.asObj(fromObj);
                String fromId = LdJson.str(from, "id", "");
                long fromPort = LdJson.lng(from, "port", 0L);
                String host = (remoteHost != null && remoteHost.length() > 0) ? remoteHost : LdJson.str(from, "ip", "");
                if (fromPort > 0 && host != null && host.length() > 0) {
                    PeerInfo p = new PeerInfo();
                    p.nodeId = fromId.length() > 0 ? fromId : null;
                    p.host = host;
                    p.port = (int) fromPort;
                    p.name = LdJson.str(from, "name", host);
                    p.platform = LdJson.str(from, "platform", "android");
                    p.lastSeenMs = System.currentTimeMillis();
                    boolean isNew = fromId.length() > 0 && peers.get("id:" + fromId) == null;
                    registerPeer(p);
                    if (isNew) {
                        final PeerInfo np = p;
                        enqueueNetTask(new Runnable() { @Override public void run() { try { pullAndPushWithPeer(np); } catch (Exception ignored) {} } });
                    }
                    broadcastOnlineDevices();
                }
            }
            String remoteBg = LdJson.str(meta, "bg_v", "");
            if (remoteBg.length() > 0 && !remoteBg.equals(store.getBgV()) && remoteHost != null) {
                long fromPort = meta.get("from") instanceof Map ? LdJson.lng(LdJson.asObj(meta.get("from")), "port", 0L) : 0L;
                if (fromPort > 0) {
                    final String src = "http://" + remoteHost + ":" + fromPort;
                    enqueueNetTask(new Runnable() { @Override public void run() { syncBackgroundFromUrl(src, remoteBg); } });
                }
            }
        }
    }

    public Map<String, Object> handlePull(Map<String, Object> body, String remoteHost) {
        long proto = LdJson.lng(body, "proto", 1L);
        if (proto != PROTO) throw new IllegalArgumentException("INVALID_MESSAGE");
        List<String> ids = toStringList(body.get("ids"));
        List<String> tombs = toStringList(body.get("tombs"));

        Object fromObj = body.get("from");
        if (fromObj instanceof Map) {
            Map<String, Object> from = LdJson.asObj(fromObj);
            long fromPort = LdJson.lng(from, "port", 0L);
            String fromId = LdJson.str(from, "id", "");
            String host = (remoteHost != null && remoteHost.length() > 0) ? remoteHost : LdJson.str(from, "ip", "");
            if (fromPort > 0 && host != null && host.length() > 0) {
                PeerInfo p = new PeerInfo();
                p.nodeId = fromId.length() > 0 ? fromId : null;
                p.host = host;
                p.port = (int) fromPort;
                p.name = LdJson.str(from, "name", host);
                p.platform = LdJson.str(from, "platform", "android");
                p.lastSeenMs = System.currentTimeMillis();
                boolean isNew = fromId.length() > 0 && peers.get("id:" + fromId) == null;
                registerPeer(p);
                if (isNew) broadcastOnlineDevices();
                final PeerInfo target = p;
                final Set<String> callerIds = new HashSet<String>(ids);
                final Set<String> callerTombs = new HashSet<String>(tombs);
                enqueueNetTask(new Runnable() {
                    @Override public void run() {
                        try { pushLocalStateToPeer(target, callerIds, callerTombs); } catch (Exception ignored) { }
                    }
                });
            }
        }

        Map<String, Object> missing = store.pullMissing(ids, tombs, SYNC_PULL_BATCH_MAX);
        Map<String, Object> out = new LinkedHashMap<String, Object>(missing);
        out.put("ok", true);
        out.put("bg_v", store.getBgV());
        Map<String, Object> node = new LinkedHashMap<String, Object>();
        node.put("id", nodeId);
        node.put("name", nodeName);
        node.put("platform", getPlatform());
        out.put("node", node);
        return out;
    }

    public void pushLocalStateToPeer(PeerInfo target, Set<String> targetIds, Set<String> targetTombs) {
        List<Map<String, Object>> mine = store.listMessages();
        List<Map<String, Object>> diff = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> m : mine) {
            String id = LdJson.str(m, "id", "");
            if (targetIds != null && targetIds.contains(id)) continue;
            diff.add(m);
        }
        for (int i = 0; i < diff.size(); i += 200) {
            List<Map<String, Object>> chunk = diff.subList(i, Math.min(diff.size(), i + 200));
            pushDeltaToUrl("http://" + target.host + ":" + target.port, chunk, new ArrayList<String>(), new ArrayList<Map<String, Object>>());
        }
        List<String> myTombs = store.tombstoneIds();
        List<String> tdiff = new ArrayList<String>();
        for (String t : myTombs) if (targetTombs == null || !targetTombs.contains(t)) tdiff.add(t);
        for (int i = 0; i < tdiff.size(); i += 500) {
            List<String> chunk = tdiff.subList(i, Math.min(tdiff.size(), i + 500));
            pushDeltaToUrl("http://" + target.host + ":" + target.port, new ArrayList<Map<String, Object>>(), chunk, new ArrayList<Map<String, Object>>());
        }
    }

    public void pushStarsToPeers(final List<Map<String, Object>> stars) {
        enqueueNetTask(new Runnable() {
            @Override public void run() { pushDeltaToAllPeers(new ArrayList<Map<String, Object>>(), new ArrayList<String>(), stars); }
        });
    }

    public void pushTombsToPeers(final List<String> tombs) {
        enqueueNetTask(new Runnable() {
            @Override public void run() { pushDeltaToAllPeers(new ArrayList<Map<String, Object>>(), tombs, new ArrayList<Map<String, Object>>()); }
        });
    }

    private void pushDeltaToAllPeers(List<Map<String, Object>> msgs, List<String> tombs, List<Map<String, Object>> stars) {
        for (PeerInfo p : activePeerTargets()) {
            try {
                pushDeltaToUrl("http://" + p.host + ":" + p.port, msgs, tombs, stars);
                p.lastSeenMs = System.currentTimeMillis();
            } catch (Exception ignored) {
            }
        }
    }

    private boolean pushDeltaToUrl(String baseUrl, List<Map<String, Object>> msgs, List<String> tombs, List<Map<String, Object>> stars) {
        Map<String, Object> body = new LinkedHashMap<String, Object>();
        body.put("proto", (long) PROTO);
        body.put("msgs", msgs);
        body.put("tombstones", tombs);
        body.put("stars", stars);
        body.put("bg_v", store.getBgV());
        body.put("from", selfFromMap());
        HttpResp r = postJson(baseUrl + "/api/sync/push", LdJson.stringify(body), groupKey);
        return r.code == 200;
    }

    private Map<String, Object> selfFromMap() {
        Map<String, Object> f = new LinkedHashMap<String, Object>();
        f.put("id", nodeId);
        f.put("name", nodeName);
        f.put("port", (long) getPort());
        f.put("platform", getPlatform());
        return f;
    }

    /** Bidirectional convergence with one peer: pull what we lack; handler also pushes what peer lacks to us. */
    public void pullAndPushWithPeer(PeerInfo p) {
        if (p == null || isSelfAddress(p.host, p.port)) return;
        String key = p.addrKey();
        if (!pullInFlight.add(key)) return;
        try {
            String baseUrl = "http://" + p.host + ":" + p.port;
            Set<String> localIds = new HashSet<String>();
            int rounds = 0;
            while (rounds++ < 60) {
                for (Map<String, Object> m : store.listMessages()) localIds.add(LdJson.str(m, "id", ""));
                Map<String, Object> body = new LinkedHashMap<String, Object>();
                body.put("proto", (long) PROTO);
                body.put("ids", new ArrayList<String>(localIds));
                body.put("tombs", store.tombstoneIds());
                body.put("from", selfFromMap());
                HttpResp r = postJson(baseUrl + "/api/sync/pull", LdJson.stringify(body), groupKey);
                if (r.code != 200) return;
                Map<String, Object> resp = LdJson.parseObj(r.body);
                Object nodeObj = resp.get("node");
                if (nodeObj instanceof Map) {
                    Map<String, Object> nm = LdJson.asObj(nodeObj);
                    PeerInfo info = new PeerInfo();
                    info.nodeId = LdJson.str(nm, "id", null);
                    info.name = LdJson.str(nm, "name", p.host);
                    info.platform = LdJson.str(nm, "platform", "android");
                    info.host = p.host;
                    info.port = p.port;
                    info.lastSeenMs = System.currentTimeMillis();
                    registerPeer(info);
                } else {
                    p.lastSeenMs = System.currentTimeMillis();
                }
                List<Map<String, Object>> msgs = toMapList(resp.get("msgs"));
                List<String> tombs = toStringList(resp.get("tombstones"));
                if (!msgs.isEmpty() || !tombs.isEmpty()) {
                    PeerStore.MergeResult res = store.mergeBatch(msgs, tombs, null);
                    applyMergedSideEffects(res, null, null);
                }
                String remoteBg = LdJson.str(resp, "bg_v", "");
                if (remoteBg.length() > 0 && !remoteBg.equals(store.getBgV())) {
                    syncBackgroundFromUrl(baseUrl, remoteBg);
                }
                // Also proactively offer our missing-to-peer messages (in case peer only answered pull without push-back).
                boolean more = LdJson.bool(resp, "has_more", false);
                if (!more && msgs.isEmpty() && tombs.isEmpty()) break;
            }
            broadcastOnlineDevices();
            // After learning peer's nodeId, peer learns ours via from map and pushes its diff via handlePull->our push above.
        } catch (Exception ignored) {
        } finally {
            pullInFlight.remove(key);
        }
    }

    // ================= 后台周期任务与 UDP 发现 =================
    private void safeTickReconcile() {
        if (!running) return;
        try {
            List<PeerInfo> targets = activePeerTargets();
            for (PeerInfo p : targets) {
                try { pullAndPushWithPeer(p); } catch (Exception ignored) { }
            }
            // Re-enqueue waiting_peer file downloads periodically
            retryWaitingFiles();
            long now = System.currentTimeMillis();
            boolean changed = false;
            for (PeerInfo p : peers.values()) {
                // prune stale non-seed peers from active list for UI count (keep seeds retrying)
            }
            onlinePeersSnapshot(); // touch nothing; broadcast below keeps UI fresh
            broadcastOnlineDevices();
        } catch (Throwable ignored) {
        }
    }

    static String beaconProof(String groupKey, long nowMs) {
        long bucket = nowMs / 30000L;
        String a = NodeUtil.hmacSha256Hex(groupKey, "ld-beacon-v1:" + bucket).substring(0, 16);
        return a;
    }

    static boolean verifyBeaconProof(String groupKey, String proof, long nowMs) {
        if (proof == null) return false;
        long bucket = nowMs / 30000L;
        for (long d = -1; d <= 1; d++) {
            String expected = NodeUtil.hmacSha256Hex(groupKey, "ld-beacon-v1:" + (bucket + d)).substring(0, 16);
            if (NodeUtil.constTimeEquals(expected, proof)) return true;
        }
        return false;
    }

    private void safeBeaconTick() {
        if (!running || !udpEnabled) return;
        try {
            int lp = getPort();
            String payload = PEER_DISCOVERY_PREFIX + "|" + nodeId + "|" + lp + "|android|" + beaconProof(groupKey, System.currentTimeMillis());
            byte[] data = payload.getBytes(StandardCharsets.UTF_8);
            DatagramSocket s = udpSocket;
            if (s == null || s.isClosed()) return;
            String lan = getLanIp();
            List<String> targets = new ArrayList<String>(Arrays.asList("255.255.255.255", "127.255.255.255", "127.0.0.1"));
            int dot = lan.lastIndexOf('.');
            if (dot > 0) targets.add(lan.substring(0, dot + 1) + "255");
            for (String t : targets) {
                try {
                    s.send(new DatagramPacket(data, data.length, InetAddress.getByName(t), udpPort));
                } catch (Exception ignored) { }
            }
        } catch (Throwable ignored) {
        }
    }

    private void startUdp() {
        try {
            final DatagramSocket sock = new DatagramSocket(null);
            sock.setReuseAddress(true);
            try {
                sock.bind(new InetSocketAddress(udpPort));
            } catch (IOException bindFail) {
                sock.bind(new InetSocketAddress(0)); // fallback ephemeral receive port; unicast seeds still work
            }
            sock.setSoTimeout(2000);
            sock.setBroadcast(true);
            udpSocket = sock;
            udpRecvThread = new Thread(new Runnable() {
                @Override public void run() {
                    byte[] buf = new byte[2048];
                    while (running && !sock.isClosed()) {
                        try {
                            DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                            sock.receive(pkt);
                            String text = new String(pkt.getData(), pkt.getOffset(), pkt.getLength(), StandardCharsets.UTF_8).trim();
                            handleBeaconText(text, pkt.getAddress().getHostAddress());
                        } catch (SocketException se) {
                            if (sock.isClosed()) break;
                        } catch (Exception ignored) { }
                    }
                }
            }, "ld-udp-recv");
            udpRecvThread.setDaemon(true);
            udpRecvThread.start();
        } catch (IOException ignored) {
        }
    }

    public void handleBeaconText(String text, String fromIp) {
        if (text == null || !text.startsWith(PEER_DISCOVERY_PREFIX + "|")) return;
        String[] parts = text.split("\\|");
        if (parts.length < 5) return;
        String senderNodeId = parts[1];
        int port;
        try { port = Integer.parseInt(parts[2]); } catch (NumberFormatException e) { return; }
        String platform = parts[3];
        String proof = parts[4];
        // Security: UDP beacon must never contain group_key; only HMAC proof accepted.
        if (text.contains(groupKey)) return;
        if (!verifyBeaconProof(groupKey, proof, System.currentTimeMillis())) return;
        if (senderNodeId.equals(nodeId)) return;
        PeerInfo p = new PeerInfo();
        p.nodeId = senderNodeId;
        p.host = fromIp;
        p.port = port;
        p.name = fromIp;
        p.platform = platform;
        p.lastSeenMs = System.currentTimeMillis();
        boolean isNew = peers.get("id:" + senderNodeId) == null;
        registerPeer(p);
        if (isNew) {
            broadcastOnlineDevices();
            final PeerInfo np = p;
            enqueueNetTask(new Runnable() { @Override public void run() { try { pullAndPushWithPeer(np); } catch (Exception ignored) {} } });
        }
    }

    public String getLanIp() {
        try {
            Enumeration<NetworkInterface> nifs = NetworkInterface.getNetworkInterfaces();
            String best = null;
            while (nifs != null && nifs.hasMoreElements()) {
                NetworkInterface ni = nifs.nextElement();
                if (!ni.isUp() || ni.isLoopback() || ni.isVirtual()) continue;
                Enumeration<InetAddress> addrs = ni.getInetAddresses();
                while (addrs.hasMoreElements()) {
                    InetAddress a = addrs.nextElement();
                    if (a instanceof Inet4Address && !a.isLoopbackAddress() && !a.isLinkLocalAddress()) {
                        String h = a.getHostAddress();
                        if (h.startsWith("198.18.") || h.startsWith("198.19.")) continue;
                        if (h.startsWith("192.168.")) return h;
                        if (best == null) best = h;
                    }
                }
            }
            if (best != null) return best;
        } catch (Exception ignored) { }
        return "127.0.0.1";
    }

    // ================= 文件获取（Range 续传 + 多源回退基础） =================
    public void scheduleAutoFetchForFiles(List<Map<String, Object>> msgs) {
        for (final Map<String, Object> m : msgs) {
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            String fid = LdJson.str(m, "file_id", sn);
            if ("text".equals(type) || sn.length() == 0) continue;
            File local = adapter.localFile(sn);
            long expected = LdJson.lng(m, "size", 0L);
            if (local != null && local.isFile() && (expected <= 0 || local.length() == expected)) {
                fileStates.put(fid, "local_ready");
                store.putFileRecord(fid, local.getAbsolutePath(), local.length(), "local_ready");
                continue;
            }
            if (!fileInFlight.add(fid)) continue;
            fileStates.put(fid, "queued");
            fileExecutor.execute(new Runnable() {
                @Override public void run() {
                    try {
                        fetchFileWithRetries(m);
                    } finally {
                        fileInFlight.remove(fid);
                    }
                }
            });
        }
    }

    private void fetchFileWithRetries(Map<String, Object> msg) {
        String sn = LdJson.str(msg, "saved_name", "");
        String fid = LdJson.str(msg, "file_id", sn);
        String mid = LdJson.str(msg, "id", "");
        long expected = LdJson.lng(msg, "size", 0L);
        // Large file guard: >200MB not auto-downloaded; user click calls requestManualFile().
        if (expected > 200L * 1024L * 1024L) {
            fileStates.put(fid, "queued");
            return;
        }
        for (int attempt = 0; attempt <= FILE_DOWNLOAD_MAX_RETRIES; attempt++) {
            if (!running) return;
            fileStates.put(fid, "downloading");
            List<PeerInfo> ordered = orderedSourcesFor(msg);
            for (PeerInfo p : ordered) {
                if (tryDownloadFromPeer(p, msg)) {
                    fileStates.put(fid, "local_ready");
                    downloadFailures.put(fid, 0);
                    broadcastFileReady(msg);
                    return;
                }
            }
            // No source available right now
            List<PeerInfo> online = onlinePeersSnapshot();
            if (ordered.isEmpty() || online.isEmpty()) {
                fileStates.put(fid, "waiting_peer");
                broadcastUi(mapOf("type", "file_state", "id", mid, "file_id", fid, "state", "waiting_peer"));
                return;
            }
            fileStates.put(fid, "queued");
            try { Thread.sleep(1500L); } catch (InterruptedException ie) { Thread.currentThread().interrupt(); return; }
        }
        downloadFailures.put(fid, downloadFailures.containsKey(fid) ? downloadFailures.get(fid) + 1 : 1);
        fileStates.put(fid, "failed");
        broadcastUi(mapOf("type", "file_state", "id", mid, "file_id", fid, "state", "failed"));
    }

    public List<PeerInfo> orderedSourcesFor(Map<String, Object> msg) {
        String originId = LdJson.str(msg, "origin_id", "");
        String senderSaved = LdJson.str(msg, "saved_name", "");
        List<PeerInfo> all = activePeerTargets();
        List<PeerInfo> ordered = new ArrayList<PeerInfo>();
        for (PeerInfo p : all) if (p.nodeId != null && p.nodeId.equals(originId)) ordered.add(p);
        for (PeerInfo p : all) if (!ordered.contains(p)) ordered.add(p);
        return ordered;
    }

    public boolean tryDownloadFromPeer(PeerInfo p, Map<String, Object> msg) {
        String sn = safeFileName(LdJson.str(msg, "saved_name", ""));
        if (sn.length() == 0) return false;
        long expected = LdJson.lng(msg, "size", 0L);
        File dest = new File(adapter.filesDir(), sn);
        if (dest.isFile() && (expected <= 0 || dest.length() == expected)) {
            store.putFileRecord(LdJson.str(msg, "file_id", sn), dest.getAbsolutePath(), dest.length(), "local_ready");
            fileStates.put(LdJson.str(msg, "file_id", sn), "local_ready");
            return true;
        }
        File dir = adapter.filesDir();
        if (!dir.isDirectory()) dir.mkdirs();
        File part = new File(dir, sn + ".part");
        long existing = part.isFile() ? part.length() : 0L;
        HttpURLConnection conn = null;
        InputStream in = null;
        OutputStream out = null;
        try {
            URL u = new URL("http://" + p.host + ":" + p.port + "/files/" + NodeUtil.urlEncode(sn));
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(SYNC_HTTP_TIMEOUT_MS);
            conn.setReadTimeout(30000);
            conn.setInstanceFollowRedirects(false);
            conn.setUseCaches(false);
            conn.setRequestProperty("X-Group-Key", groupKey);
            conn.setRequestProperty("Connection", "close");
            if (existing > 0) conn.setRequestProperty("Range", "bytes=" + existing + "-");
            int code = conn.getResponseCode();
            boolean append = false;
            if (code == 206 && existing > 0) append = true;
            else if (code == 200) existing = 0L;
            else return false;
            String msgId = LdJson.str(msg, "id", "");
            long totalLen = parseTotalLength(conn.getHeaderField("Content-Range"));
            if (totalLen <= 0) totalLen = expected > 0 ? expected : (existing + conn.getContentLengthLong());
            in = new BufferedInputStream(conn.getInputStream());
            out = new FileOutputStream(part, append);
            byte[] buf = new byte[65536];
            long written = existing;
            int lastPct = (int) (totalLen > 0 ? written * 100 / totalLen : 0);
            int n;
            while ((n = in.read(buf)) != -1) {
                if (!running) break;
                out.write(buf, 0, n);
                written += n;
                if (totalLen > 0) {
                    int pct = (int) Math.min(100L, written * 100L / totalLen);
                    if (pct - lastPct >= 5 || pct == 100) {
                        lastPct = pct;
                        Map<String, Object> pr = new LinkedHashMap<String, Object>();
                        pr.put("type", "recv_progress");
                        pr.put("id", msgId);
                        pr.put("pct", (long) pct);
                        broadcastUi(pr);
                    }
                }
            }
            out.close();
            out = null;
            in.close();
            in = null;
            if (!running) return false;
            long finalLen = part.length();
            if (expected > 0 && finalLen != expected) return false; // keep .part for resume on next attempt
            if (dest.exists() && !dest.delete()) return false;
            if (!part.renameTo(dest)) return false;
            store.putFileRecord(LdJson.str(msg, "file_id", sn), dest.getAbsolutePath(), dest.length(), "local_ready");
            fileStates.put(LdJson.str(msg, "file_id", sn), "local_ready");
            adapter.onFileReady(LdJson.str(msg, "file_id", sn), sn, dest, dest.length());
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            try { if (out != null) out.close(); } catch (Exception ignored) { }
            try { if (in != null) in.close(); } catch (Exception ignored) { }
            if (conn != null) conn.disconnect();
        }
    }

    public File resolveFileBlocking(String savedName, long expectedSize) {
        File local = adapter.localFile(savedName);
        if (local != null && local.isFile() && (expectedSize <= 0 || local.length() == expectedSize)) return local;
        Map<String, Object> msg = findMessageBySavedName(savedName);
        if (msg == null) {
            msg = new LinkedHashMap<String, Object>();
            msg.put("id", savedName);
            msg.put("saved_name", savedName);
            msg.put("size", expectedSize);
            msg.put("type", "file");
        }
        List<PeerInfo> ordered = orderedSourcesFor(msg);
        for (PeerInfo p : ordered) {
            if (tryDownloadFromPeer(p, msg)) {
                File f = adapter.localFile(savedName);
                if (f != null && f.isFile()) {
                    broadcastFileReady(msg);
                    return f;
                }
            }
        }
        return adapter.localFile(savedName);
    }

    public Map<String, Object> findMessageBySavedName(String savedName) {
        for (Map<String, Object> m : store.listMessages()) {
            if (savedName.equals(LdJson.str(m, "saved_name", null))) return m;
        }
        return null;
    }

    public void retryWaitingFiles() {
        for (Map<String, Object> m : store.listMessages()) {
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            if ("text".equals(type) || sn.length() == 0) continue;
            String fid = LdJson.str(m, "file_id", sn);
            String st = fileStates.get(fid);
            if ("failed".equals(st) || "local_ready".equals(st)) continue;
            File local = adapter.localFile(sn);
            if (local != null && local.isFile()) continue;
            if ("waiting_peer".equals(st) || st == null) {
                scheduleAutoFetchForFiles(Collections.singletonList(m));
            }
        }
    }

    private void broadcastFileReady(Map<String, Object> msg) {
        String mid = LdJson.str(msg, "id", "");
        String fid = LdJson.str(msg, "file_id", "");
        Map<String, Object> fr = new LinkedHashMap<String, Object>();
        fr.put("type", "file_ready");
        fr.put("id", mid);
        fr.put("file_id", fid);
        fr.put("size", LdJson.lng(msg, "size", 0L));
        broadcastUi(fr);
        broadcastUi(mapOf("type", "recv_progress", "id", mid, "pct", 100L));
    }

    public Map<String, String> getFileStates() {
        return new LinkedHashMap<String, String>(fileStates);
    }

    // ================= 背景同步 =================
    public Map<String, Object> setLocalBackground(byte[] data) throws IOException {
        if (data == null || data.length == 0 || data.length > BG_MAX_BYTES) throw new IllegalArgumentException("FILE_TOO_LARGE");
        NodeUtil.writeAtomic(bgFile, data, false);
        String bgv = String.valueOf(System.currentTimeMillis());
        store.setBgV(bgv);
        Map<String, Object> bcast = mapOf("type", "background", "action", "set", "v", bgv);
        broadcastUi(bcast);
        // Push bg_v hint to peers; they will pull bytes from us or from whoever has newer bg_v.
        for (PeerInfo p : activePeerTargets()) {
            pushDeltaToUrl("http://" + p.host + ":" + p.port, new ArrayList<Map<String, Object>>(), new ArrayList<String>(), new ArrayList<Map<String, Object>>());
        }
        return mapOf("status", "ok", "bg_v", bgv, "v", bgv, "size", (long) data.length);
    }

    public void syncBackgroundFromUrl(String baseUrl, String expectedBgV) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(baseUrl + "/api/background").openConnection();
            conn.setConnectTimeout(SYNC_HTTP_TIMEOUT_MS);
            conn.setReadTimeout(15000);
            conn.setInstanceFollowRedirects(false);
            conn.setRequestProperty("X-Group-Key", groupKey);
            int code = conn.getResponseCode();
            if (code == 404) {
                bgFile.delete();
                store.setBgV(expectedBgV);
                broadcastUi(mapOf("type", "background", "action", "clear", "v", expectedBgV));
                return;
            }
            if (code != 200) return;
            InputStream in = conn.getInputStream();
            byte[] data = NodeUtil.readAllBytes(in);
            in.close();
            if (data.length == 0 || data.length > BG_MAX_BYTES) return;
            NodeUtil.writeAtomic(bgFile, data, false);
            store.setBgV(expectedBgV);
            broadcastUi(mapOf("type", "background", "action", "set", "v", expectedBgV));
        } catch (Exception ignored) {
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    // ================= 纯 Java HTTP 客户端工具（绕过系统代理直连） =================
    public static final class HttpResp {
        public final int code;
        public final String body;
        HttpResp(int code, String body) { this.code = code; this.body = body; }
    }

    public HttpResp postJson(String urlStr, String jsonBody, String keyOverride) {
        HttpURLConnection conn = null;
        try {
            URL u = new URL(urlStr);
            conn = (HttpURLConnection) u.openConnection();
            conn.setConnectTimeout(SYNC_HTTP_TIMEOUT_MS);
            conn.setReadTimeout(SYNC_HTTP_TIMEOUT_MS);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setInstanceFollowRedirects(false);
            conn.setUseCaches(false);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("Connection", "close");
            String gk = keyOverride != null ? keyOverride : groupKey;
            if (gk != null) conn.setRequestProperty("X-Group-Key", gk);
            byte[] bytes = jsonBody.getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(bytes.length);
            OutputStream out = conn.getOutputStream();
            out.write(bytes);
            out.close();
            int code = conn.getResponseCode();
            InputStream stream = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = "";
            if (stream != null) {
                text = new String(NodeUtil.readAllBytes(stream), StandardCharsets.UTF_8);
                stream.close();
            }
            return new HttpResp(code, text);
        } catch (Exception e) {
            return new HttpResp(0, e.toString());
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static long parseTotalLength(String contentRange) {
        if (contentRange == null) return -1L;
        int slash = contentRange.lastIndexOf('/');
        if (slash < 0) return -1L;
        try { return Long.parseLong(contentRange.substring(slash + 1).trim()); } catch (Exception e) { return -1L; }
    }

    public static String safeFileName(String name) {
        String n = (name == null ? "" : name).replace('\\', '/');
        int idx = n.lastIndexOf('/');
        if (idx >= 0) n = n.substring(idx + 1);
        if (n.contains("..") || n.length() == 0) return n.equals("..") ? "" : n.replace("..", "_");
        return n;
    }

    private static List<Map<String, Object>> toMapList(Object o) {
        List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
        for (Object item : LdJson.asArr(o)) {
            if (item instanceof Map) out.add(LdJson.asObj(item));
        }
        return out;
    }

    private static List<String> toStringList(Object o) {
        List<String> out = new ArrayList<String>();
        for (Object item : LdJson.asArr(o)) {
            if (item instanceof String) out.add((String) item);
        }
        return out;
    }

    private static Map<String, Object> mapOf(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        for (int i = 0; i + 1 < kv.length; i += 2) m.put(String.valueOf(kv[i]), kv[i + 1]);
        return m;
    }

    private void enqueueNetTask(Runnable r) {
        ExecutorService ex = netExecutor;
        if (running && ex != null && !ex.isShutdown()) {
            try { ex.execute(r); } catch (Exception ignored) { }
        }
    }

    public PeerHttpServer getHttpServer() { return httpServer; }
}
