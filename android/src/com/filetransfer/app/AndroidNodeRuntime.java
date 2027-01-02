package com.filetransfer.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.util.Log;

import com.filetransfer.node.LdJson;
import com.filetransfer.node.NodeFileAdapter;
import com.filetransfer.node.NodeUtil;
import com.filetransfer.node.PeerNodeEngine;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;

/**
 * Android host runtime binding the pure-Java PeerNodeEngine into Android app storage/assets/lifecycle.
 * Singleton per process: survives Activity recreation; NodeService keeps it alive in background.
 */
public final class AndroidNodeRuntime {
    private static final String TAG = "LinkDropNode";
    private static final String PREFS = "linkdrop_node_runtime";
    private static final int DEFAULT_PORT = 18765;

    private static volatile AndroidNodeRuntime sInstance;

    public static AndroidNodeRuntime get(Context ctx) {
        if (sInstance == null) {
            synchronized (AndroidNodeRuntime.class) {
                if (sInstance == null) {
                    sInstance = new AndroidNodeRuntime(ctx.getApplicationContext());
                }
            }
        }
        return sInstance;
    }

    private final Context appCtx;
    private final SharedPreferences prefs;
    private PeerNodeEngine engine;
    private int port = DEFAULT_PORT;
    private WifiManager.MulticastLock multicastLock;

    private AndroidNodeRuntime(Context appCtx) {
        this.appCtx = appCtx;
        this.prefs = appCtx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        this.port = prefs.getInt("http_port", DEFAULT_PORT);
    }

    public synchronized void ensureStarted(String deviceName) {
        if (engine != null && port > 0) return;
        final File filesDir = new File(appCtx.getFilesDir(), "node/files");
        if (!filesDir.isDirectory()) filesDir.mkdirs();

        NodeFileAdapter adapter = new NodeFileAdapter() {
            @Override public File filesDir() {
                if (!filesDir.isDirectory()) filesDir.mkdirs();
                return filesDir;
            }

            @Override public String saveUpload(String originalName, InputStream in) throws IOException {
                String base = PeerNodeEngine.safeFileName(originalName);
                if (base.length() == 0 || base.contains("..")) base = "file.bin";
                String stem = base, ext = "";
                int dot = base.lastIndexOf('.');
                if (dot >= 0) { stem = base.substring(0, dot); ext = base.substring(dot); }
                File target = new File(filesDir, base);
                for (int i = 1; target.exists() && i < 100000; i++) {
                    target = new File(filesDir, stem + " (" + i + ")" + ext);
                }
                File part = new File(filesDir, target.getName() + ".upload.part");
                FileOutputStream out = new FileOutputStream(part);
                try {
                    byte[] buf = new byte[262144];
                    int n;
                    while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
                    out.flush();
                } finally {
                    out.close();
                }
                if (target.exists()) target.delete();
                if (!part.renameTo(target)) throw new IOException("发布上传文件失败");
                return target.getName();
            }

            @Override public String saveUploadFile(String originalName, File tmpFile) throws IOException {
                if (tmpFile == null || !tmpFile.isFile()) throw new IOException("临时上传文件不存在");
                String base = PeerNodeEngine.safeFileName(originalName);
                if (base.length() == 0 || base.contains("..")) base = "file.bin";
                String stem = base, ext = "";
                int dot = base.lastIndexOf('.');
                if (dot >= 0) { stem = base.substring(0, dot); ext = base.substring(dot); }
                File target = new File(filesDir, base);
                for (int i = 1; target.exists() && i < 100000; i++) {
                    target = new File(filesDir, stem + " (" + i + ")" + ext);
                }
                if (tmpFile.renameTo(target)) {
                    return target.getName();
                }
                // Fallback to streaming copy only when cross-filesystem rename fails
                FileInputStream fis = new FileInputStream(tmpFile);
                try {
                    return saveUpload(originalName, fis);
                } finally {
                    fis.close();
                }
            }

            @Override public File localFile(String savedName) {
                if (savedName == null) return null;
                File f = new File(filesDir, new File(savedName).getName());
                return f.isFile() ? f : null;
            }

            @Override public InputStream openWebAsset(String name) throws IOException {
                if (!"index.html".equals(name) && !"app.css".equals(name) && !"app.js".equals(name)
                        && !"apple-touch-icon.png".equals(name) && !"favicon-16.png".equals(name)
                        && !"favicon-16@2x.png".equals(name)) return null;
                try {
                    return appCtx.getAssets().open("web/" + name);
                } catch (IOException e) {
                    return null;
                }
            }

            @Override public void onFileReady(String fileId, String savedName, File localFile, long size) {
                // Keep the private copy for multi-source serving, then immediately publish the
                // user-visible copy into Pictures/LinkDrop or Download/LinkDrop.
                if (fileId != null && localFile != null) {
                    prefs.edit().putString("fid_" + fileId, localFile.getAbsolutePath()).apply();
                }
                if (localFile == null || !localFile.isFile()) return;
                String msgId = "";
                try {
                    PeerNodeEngine eng = AndroidNodeRuntime.this.engine;
                    if (eng != null) {
                        java.util.Map<String, Object> m = eng.findMessageBySavedName(savedName);
                        if (m != null) msgId = LdJson.str(m, "id", "");
                    }
                } catch (Exception ignored) {
                }
                try {
                    String kind = PublicStore.kindForName(savedName);
                    PublicStore.export(appCtx, localFile, savedName, kind, msgId, localFile.length());
                    Log.i(TAG, "published to public: " + savedName);
                } catch (Exception e) {
                    Log.w(TAG, "public export failed for " + savedName + ": " + e.getMessage());
                }
            }

            @Override public void onProgress(String msgId, int pct) {
            }
        };

        File dataDir = new File(appCtx.getFilesDir(), "node");
        dataDir.mkdirs();
        PeerNodeEngine eng = new PeerNodeEngine(dataDir, adapter, null, deviceName);
        eng.setDiscoveryConfig(true, PeerNodeEngine.DEFAULT_UDP_PORT);
        try {
            int bound = eng.start(prefs.getInt("http_port", DEFAULT_PORT), "0.0.0.0");
            this.engine = eng;
            this.port = bound;
            prefs.edit().putInt("http_port", bound).putString("group_key", eng.getGroupKey()).apply();
            acquireMulticastLock();
        } catch (IOException e) {
            try { eng.stop(); } catch (Exception ignored) { }
            throw new RuntimeException("本机同步端口绑定失败: " + e.getMessage(), e);
        }
    }

    /** Private node cache file for a saved_name, if already downloaded. */
    public File localFileFor(String savedName) {
        if (savedName == null || savedName.length() == 0) return null;
        File f = new File(new File(appCtx.getFilesDir(), "node/files"), new File(savedName).getName());
        return f.isFile() ? f : null;
    }

    /** Publish a private node file to Pictures/LinkDrop or Download/LinkDrop; null if already done. */
    public Uri exportToPublic(String msgId, File local, String displayName, String kind, long size) {
        if (local == null || !local.isFile()) return null;
        try {
            return PublicStore.export(appCtx, local, displayName, kind, msgId, size > 0 ? size : local.length());
        } catch (Exception e) {
            Log.w(TAG, "exportToPublic failed: " + e.getMessage());
            return null;
        }
    }

    public void kickSync() {
        try {
            PeerNodeEngine eng = engine;
            if (eng != null) eng.kickSync();
        } catch (Exception e) {
            Log.w(TAG, "kickSync failed: " + e.getMessage());
        }
    }

    /** User tapped a not-yet-ready file: put it on the native urgent queue (single downloader). */
    public String requestFile(String msgId, String savedName, long size) {
        try {
            ensureStarted(null);
            if (engine == null) return "not_ready";
            return engine.requestManualFetch(msgId, null);
        } catch (Exception e) {
            Log.w(TAG, "requestFile failed: " + e.getMessage());
            return "failed";
        }
    }

    private void acquireMulticastLock() {
        try {
            if (multicastLock != null && multicastLock.isHeld()) return;
            WifiManager wm = (WifiManager) appCtx.getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                WifiManager.MulticastLock ml = wm.createMulticastLock("linkdrop_peer_discovery");
                ml.setReferenceCounted(true);
                ml.acquire();
                multicastLock = ml;
            }
        } catch (Exception e) {
            Log.w(TAG, "MulticastLock unavailable: " + e.getClass().getSimpleName());
        }
    }

    public synchronized int getPort() {
        return engine != null ? engine.getPort() : port;
    }

    public synchronized String getLocalBaseUrl() {
        return "http://127.0.0.1:" + getPort();
    }

    public synchronized PeerNodeEngine getEngine() {
        if (engine == null) ensureStarted("安卓设备");
        return engine;
    }

    public String getGroupInfoJson() {
        PeerNodeEngine eng = getEngine();
        Map<String, Object> info = eng.getGroupInfo(eng.getLanIp(), getPort());
        // Do not expose raw group_key to anything beyond local WebView bridge call; invite JSON carries it for QR.
        info.remove("group_key");
        return LdJson.stringify(info);
    }

    /**
     * Join a device circle from QR text / LDGROUP| payload / invite URL.
     * Runs on caller thread (JS bridge thread or worker executor, never main thread).
     * Returns "ok" on success or Chinese error message.
     */
    public String joinByInviteText(String rawText) {
        try {
            PeerNodeEngine eng = getEngine();
            if (rawText == null) return "二维码内容为空";
            String s = rawText.trim();
            if (s.startsWith("LDGROUP|")) {
                String rest = s.substring("LDGROUP|".length()).trim();
                if (rest.startsWith("{")) {
                    s = rest;
                } else {
                    String b64 = rest.replace('-', '+').replace('_', '/');
                    while (b64.length() % 4 != 0) b64 += "=";
                    byte[] decoded = NodeUtil.b64Decode(b64);
                    s = new String(decoded, StandardCharsets.UTF_8).trim();
                }
            }
            Map<String, Object> inv = new HashMap<String, Object>();
            if (s.startsWith("{")) {
                JSONObject obj = new JSONObject(s);
                String gk = obj.optString("gk", "");
                String ticket = obj.optString("ticket", "");
                String ip = obj.optString("ip", "");
                long prt = obj.optLong("port", 0L);
                if ((gk == null || gk.length() < 16) && (ticket == null || ticket.length() == 0)) return "这不是 LinkDrop 设备圈邀请码";
                inv.put("gk", gk);
                inv.put("ticket", ticket);
                inv.put("ip", ip);
                inv.put("port", (long) prt);
                inv.put("node", obj.optString("node", ""));
            } else if (s.startsWith("http://") || s.startsWith("https://")) {
                Uri u = Uri.parse(s);
                String ticket = u.getQueryParameter("ticket");
                String gk = u.getQueryParameter("gk");
                if ((ticket == null || ticket.length() == 0) && (gk == null || gk.length() < 16)) return "链接里没有邀请票据";
                inv.put("ticket", ticket == null ? "" : ticket);
                inv.put("gk", gk == null ? "" : gk);
                inv.put("ip", u.getHost());
                inv.put("port", (long) (u.getPort() > 0 ? u.getPort() : 80));
            } else {
                return "这不是 LinkDrop 设备圈邀请码";
            }
            String r = eng.joinByInvite(inv);
            if ("ok".equals(r)) {
                prefs.edit().putString("group_key", eng.getGroupKey()).apply();
            }
            return r;
        } catch (Exception e) {
            return "入圈失败：" + (e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName());
        }
    }

    public void stop() {
        try { if (multicastLock != null && multicastLock.isHeld()) multicastLock.release(); } catch (Exception ignored) { }
        multicastLock = null;
        synchronized (this) {
            if (engine != null) { try { engine.stop(); } catch (Exception ignored) { } engine = null; }
        }
    }
}
