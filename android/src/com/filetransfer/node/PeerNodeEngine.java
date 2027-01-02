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
import java.io.RandomAccessFile;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Deque;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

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
    private final String lastAppVersion;
    private final File configFile;
    private final File bgFile;
    public static final String DEFAULT_LAN_GROUP_KEY = "linkdrop-open-lan-default-v1-shared";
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
    public static final List<String> FILE_STATES = Arrays.asList("local_ready", "queued", "downloading", "waiting_peer", "failed");
    private final Map<String, String> fileStates = new ConcurrentHashMap<String, String>();
    private final Map<String, String> lastBcastFileState = new ConcurrentHashMap<String, String>();
    private final Map<String, Long> waitingNextCheckMs = new ConcurrentHashMap<String, Long>();
    private volatile long waitingRetryMs = WAITING_PEER_RETRY_MS;
    private volatile long attemptBackoffMs = 1500L;

    private ExecutorService netExecutor;
    private ExecutorService fileExecutor;
    private ExecutorService fileHighExecutor;
    private ScheduledExecutorService scheduler;

    public PeerNodeEngine(File dataDir, NodeFileAdapter adapter, String groupKey, String nodeName) {
        this.dataDir = dataDir;
        if (!dataDir.isDirectory()) dataDir.mkdirs();
        this.adapter = adapter;
        this.configFile = new File(dataDir, "node_config.json");
        this.bgFile = new File(dataDir, "chat_bg.jpg");

        String nid = null, gk = null, nn = nodeName;
        String lastVer = "";
        synchronized (tickets) {
            if (configFile.isFile()) {
                try {
                    Map<String, Object> c = LdJson.parseObj(NodeUtil.readUtf8(configFile));
                    nid = LdJson.str(c, "node_id", null);
                    gk = LdJson.str(c, "group_key", null);
                    lastVer = LdJson.str(c, "last_app_version", "");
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
            if (gk == null || gk.length() < 16) gk = DEFAULT_LAN_GROUP_KEY;
            if (nn == null || nn.trim().length() == 0) nn = "安卓设备";
            this.nodeId = nid;
            this.groupKey = gk;
            this.nodeName = nn;
            this.lastAppVersion = lastVer;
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
        c.put("last_app_version", NodeUtil.APP_VERSION);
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
        fileExecutor = Executors.newFixedThreadPool(2, daemonFactory("ld-file-dl"));
        fileHighExecutor = Executors.newSingleThreadExecutor(daemonFactory("ld-file-urgent"));
        scheduler = Executors.newScheduledThreadPool(2, daemonFactory("ld-sched"));

        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override public void run() { safeTickReconcile(); }
        }, 3, 15, TimeUnit.SECONDS);
        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override public void run() { safeBeaconTick(); }
        }, 1, BEACON_INTERVAL_MS, TimeUnit.MILLISECONDS);

        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override public void run() { safeRetryWaitingTick(); }
        }, 2, 1, TimeUnit.SECONDS);
        if (udpEnabled) startUdp();
        // 版本升级一次性抢救：旧版把文件标成 failed（如 v1.7.4 空格编码 404 bug），
        // 升级到修复版后自动重试一次；同版本内 failed 仍等用户手动点（RISK-03 不变）。
        if (!NodeUtil.APP_VERSION.equals(lastAppVersion)) {
            boolean rescued = false;
            for (Map.Entry<String, String> en : fileStates.entrySet()) {
                if ("failed".equals(en.getValue())) {
                    en.setValue("queued");
                    rescued = true;
                }
            }
            if (rescued) downloadFailures.clear();
            saveConfigLocked();
        }
        // v1.7.2: on every app launch, quietly resume the newest missing files that were
        // left behind by older builds (e.g. stuck waiting_peer after a restart).
        scheduleRecentMissingFiles(10);
        return boundPort;
    }

    public synchronized void stop() {
        running = false;
        dlConnPool.closeAll();
        try { if (udpSocket != null) udpSocket.close(); } catch (Exception ignored) { }
        try { if (httpServer != null) httpServer.stop(); } catch (Exception ignored) { }
        if (scheduler != null) scheduler.shutdownNow();
        if (netExecutor != null) netExecutor.shutdownNow();
        if (fileExecutor != null) fileExecutor.shutdownNow();
        if (fileHighExecutor != null) fileHighExecutor.shutdownNow();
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
        return NodeUtil.constTimeEquals(groupKey, k) || NodeUtil.constTimeEquals(DEFAULT_LAN_GROUP_KEY, k);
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
            Map<String, Object> pairBody = new LinkedHashMap<String, Object>();
            pairBody.put("ticket", ticket);
            pairBody.put("node_id", nodeId);
            pairBody.put("port", (long) getPort());
            pairBody.put("name", nodeName);
            pairBody.put("platform", "android");
            HttpResp r = postJson("http://" + host + ":" + portL + "/api/pair", LdJson.stringify(pairBody), null);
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
        Map<String, Object> pairBody = new LinkedHashMap<String, Object>();
        pairBody.put("code", code);
        pairBody.put("node_id", nodeId);
        pairBody.put("port", (long) getPort());
        pairBody.put("name", nodeName);
        pairBody.put("platform", "android");
        HttpResp r = postJson("http://" + host + ":" + port + "/api/pair", LdJson.stringify(pairBody), null);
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
        // Authenticated/real peers are remembered as seeds across restarts so LAN reconnects
        // automatically even if UDP discovery is blocked later.
        if (p.nodeId != null && p.nodeId.length() > 0) rememberSeed(p.host, p.port);
    }

    private void rememberSeed(String host, int port) {
        if (host == null || host.length() == 0 || port <= 0) return;
        if (host.startsWith("127.") || "localhost".equals(host) || "::1".equals(host) || isSelfAddress(host, port)) return;
        String item = host + ":" + port;
        boolean added = false;
        synchronized (seeds) {
            if (!seeds.contains(item)) {
                seeds.add(item);
                added = true;
            }
        }
        if (added) {
            synchronized (tickets) { saveConfigLocked(); }
        }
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
                    enqueueNetTask(new Runnable() {
                        @Override public void run() {
                            try { retryWaitingFilesNow(); } catch (Exception ignored) { }
                        }
                    });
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
    private void safeRetryWaitingTick() {
        if (!running) return;
        try { retryWaitingFiles(); } catch (Throwable ignored) { }
    }

    public void setFileRetryTimings(long waitingMs, long attemptMs) {
        if (waitingMs > 0) this.waitingRetryMs = waitingMs;
        if (attemptMs >= 0) this.attemptBackoffMs = attemptMs;
    }

    private void setFileState(String fid, String msgId, String state) {
        if (!FILE_STATES.contains(state)) throw new IllegalArgumentException("invalid file state: " + state);
        String prev = fileStates.put(fid, state);
        if (!state.equals(lastBcastFileState.get(fid))) {
            lastBcastFileState.put(fid, state);
            broadcastUi(mapOf("type", "file_state", "id", msgId == null ? "" : msgId, "file_id", fid, "state", state));
        }
    }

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
        long _now = System.currentTimeMillis();
        if (!verifyBeaconProof(groupKey, proof, _now) && !verifyBeaconProof(DEFAULT_LAN_GROUP_KEY, proof, _now)) return;
        if (senderNodeId.equals(nodeId)) return;
        PeerInfo p = new PeerInfo();
        p.nodeId = senderNodeId;
        p.host = fromIp;
        p.port = port;
        p.name = fromIp;
        p.platform = platform;
        long now = System.currentTimeMillis();
        p.lastSeenMs = now;
        PeerInfo old = peers.get("id:" + senderNodeId);
        boolean cameOnline = old == null || old.lastSeenMs <= 0 || (now - old.lastSeenMs > PEER_HEARTBEAT_TTL_MS);
        boolean isNew = old == null;
        registerPeer(p);
        if (cameOnline) {
            enqueueNetTask(new Runnable() {
                @Override public void run() {
                    try { retryWaitingFilesNow(); } catch (Exception ignored) { }
                }
            });
        }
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

    // ================= 文件获取（多源回退 + Range 续传 + 原子落盘 + 优先级队列） =================
    public void scheduleAutoFetchForFiles(List<Map<String, Object>> msgs) {
        for (final Map<String, Object> m : msgs) {
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            String mid = LdJson.str(m, "id", "");
            String fid = LdJson.str(m, "file_id", sn);
            if ("text".equals(type) || sn.length() == 0) continue;
            File local = adapter.localFile(sn);
            long expected = LdJson.lng(m, "size", 0L);
            if (local != null && local.isFile() && (expected <= 0 || local.length() == expected)) {
                setFileState(fid, mid, "local_ready");
                store.putFileRecord(fid, local.getAbsolutePath(), local.length(), "local_ready");
                continue;
            }
            String cur = fileStates.get(fid);
            if ("failed".equals(cur)) continue; // RISK-03: paused until user tap
            if (!fileInFlight.add(fid)) continue; // single-device dedup per file_id
            setFileState(fid, mid, "queued");
            fileExecutor.execute(new Runnable() {
                @Override public void run() {
                    try {
                        Object fl = lockForFile(fid);
                        synchronized (fl) {
                            fetchFileWithRetries(m, false);
                        }
                    } finally {
                        fileInFlight.remove(fid);
                    }
                }
            });
        }
    }

    /** Manual user tap / retry: runs on high-priority executor (never blocked behind slow background queue). */
    private static final long RANGE_CONCURRENT_MIN_BYTES = 10L * 1024L * 1024L;
    private static final long RANGE_CHUNK_SIZE = 4L * 1024L * 1024L;
    private static final int RANGE_CONCURRENT_MAX_WORKERS = 4;

    private static final class PooledSocket {
        final java.net.Socket socket;
        final InputStream in;
        final OutputStream out;
        final long lastUsedMs;

        PooledSocket(java.net.Socket socket, InputStream in, OutputStream out, long lastUsedMs) {
            this.socket = socket;
            this.in = in;
            this.out = out;
            this.lastUsedMs = lastUsedMs;
        }
    }

    private static final class KeepAlivePool {
        private static final int MAX_PER_PEER = 8;
        private static final long IDLE_TTL_MS = 14000L;
        private final Map<String, Deque<PooledSocket>> pools = new HashMap<String, Deque<PooledSocket>>();

        private static String key(String host, int port) {
            return host + ":" + port;
        }

        synchronized PooledSocket acquire(String host, int port) {
            String k = key(host, port);
            Deque<PooledSocket> q = pools.get(k);
            long now = System.currentTimeMillis();
            while (q != null && !q.isEmpty()) {
                PooledSocket ps = q.pollLast();
                if (now - ps.lastUsedMs <= IDLE_TTL_MS && !ps.socket.isClosed() && ps.socket.isConnected()) {
                    return ps;
                }
                closeQuiet(ps);
            }
            return null;
        }

        synchronized void release(String host, int port, PooledSocket ps, boolean keepAlive) {
            if (ps == null) return;
            if (!keepAlive || ps.socket.isClosed()) {
                closeQuiet(ps);
                return;
            }
            String k = key(host, port);
            Deque<PooledSocket> q = pools.get(k);
            if (q == null) {
                q = new ArrayDeque<PooledSocket>();
                pools.put(k, q);
            }
            if (q.size() >= MAX_PER_PEER) {
                closeQuiet(ps);
                return;
            }
            q.addLast(new PooledSocket(ps.socket, ps.in, ps.out, System.currentTimeMillis()));
        }

        synchronized void closeAll() {
            for (Deque<PooledSocket> q : pools.values()) {
                while (!q.isEmpty()) {
                    closeQuiet(q.pollFirst());
                }
            }
            pools.clear();
        }

        private static void closeQuiet(PooledSocket ps) {
            try { if (ps != null && ps.socket != null) ps.socket.close(); } catch (Exception ignored) { }
        }
    }

    private final KeepAlivePool dlConnPool = new KeepAlivePool();
    private final Map<String, Object> fileExecLocks = new ConcurrentHashMap<String, Object>();

    private Object lockForFile(String fid) {
        synchronized (fileExecLocks) {
            Object l = fileExecLocks.get(fid);
            if (l == null) { l = new Object(); fileExecLocks.put(fid, l); }
            return l;
        }
    }

    public String requestManualFetch(String msgId, String fileId) {
        Map<String, Object> found = null;
        for (Map<String, Object> m : store.listMessages()) {
            if (msgId != null && msgId.length() > 0 && msgId.equals(LdJson.str(m, "id", ""))) { found = m; break; }
            if (fileId != null && fileId.length() > 0 && fileId.equals(LdJson.str(m, "file_id", ""))) { found = m; break; }
        }
        if (found == null) return "not_found";
        final Map<String, Object> msg = found;
        final String fid = LdJson.str(msg, "file_id", LdJson.str(msg, "saved_name", ""));
        final String mid = LdJson.str(msg, "id", "");
        String cur = fileStates.get(fid);
        if ("downloading".equals(cur)) {
            return "downloading"; // actively transferring; UI tracks open-on-finish
        }
        File local = adapter.localFile(LdJson.str(msg, "saved_name", ""));
        long expected = LdJson.lng(msg, "size", 0L);
        if (local != null && local.isFile() && (expected <= 0 || local.length() == expected)) {
            setFileState(fid, mid, "local_ready");
            return "local_ready";
        }
        downloadFailures.put(fid, 0);
        store.setFileRetry(fid, 0);
        setFileState(fid, mid, "queued");
        fileHighExecutor.execute(new Runnable() {
            @Override public void run() {
                Object fl = lockForFile(fid);
                synchronized (fl) {
                    fetchFileWithRetries(msg, true);
                }
            }
        });
        return "queued";
    }

    private void fetchFileWithRetries(Map<String, Object> msg, boolean manual) {
        String fid = LdJson.str(msg, "file_id", LdJson.str(msg, "saved_name", ""));
        String mid = LdJson.str(msg, "id", "");
        String snCheck = LdJson.str(msg, "saved_name", "");
        long expCheck = LdJson.lng(msg, "size", 0L);
        File existingLocal = adapter.localFile(snCheck);
        if (existingLocal != null && existingLocal.isFile() && (expCheck <= 0 || existingLocal.length() == expCheck)) {
            store.putFileRecord(fid, existingLocal.getAbsolutePath(), existingLocal.length(), "local_ready");
            setFileState(fid, mid, "local_ready");
            return;
        }
        long expected = LdJson.lng(msg, "size", 0L);
        if (!manual && expected > 200L * 1024L * 1024L) {
            setFileState(fid, mid, "queued");
            return;
        }
        for (int attempt = 0; attempt < FILE_DOWNLOAD_MAX_RETRIES; attempt++) {
            if (!running) return;
            setFileState(fid, mid, "downloading");
            List<PeerInfo> ordered = orderedSourcesFor(msg);
            boolean sawUnreachable = false;
            boolean sawNotFound = false;
            boolean sawTransferError = false;
            for (PeerInfo p : ordered) {
                int code = downloadFromPeerCode(p, msg);
                if (code == 0) {
                    setFileState(fid, mid, "local_ready");
                    downloadFailures.put(fid, 0);
                    store.setFileRetry(fid, 0);
                    waitingNextCheckMs.remove(fid);
                    broadcastFileReady(msg);
                    return;
                }
                if (code == 1) sawUnreachable = true;
                else if (code == 3) sawNotFound = true;
                else sawTransferError = true;
            }
            if (ordered.isEmpty() || (!sawTransferError && !sawNotFound && sawUnreachable)) {
                // Nobody is reachable right now: this is the only true "wait for the peer" case.
                setFileState(fid, mid, "waiting_peer");
                waitingNextCheckMs.put(fid, System.currentTimeMillis() + waitingRetryMs);
                return;
            }
            if (!sawTransferError && sawNotFound) {
                // A reachable peer answered 401/403/404: the file is genuinely unavailable there.
                // Do not lie to the user that the device is "not nearby".
                setFileState(fid, mid, "failed");
                return;
            }
            if (attempt + 1 < FILE_DOWNLOAD_MAX_RETRIES) {
                setFileState(fid, mid, "queued");
                try { Thread.sleep(attemptBackoffMs); } catch (InterruptedException ie) { Thread.currentThread().interrupt(); return; }
            }
        }
        store.setFileRetry(fid, store.getFileRetry(fid) + 1);
        downloadFailures.put(fid, (downloadFailures.containsKey(fid) ? downloadFailures.get(fid) : 0) + 1);
        setFileState(fid, mid, "failed");
    }

    public List<PeerInfo> orderedSourcesFor(Map<String, Object> msg) {
        String originId = LdJson.str(msg, "origin_id", "");
        List<PeerInfo> all = activePeerTargets();
        List<PeerInfo> ordered = new ArrayList<PeerInfo>();
        for (PeerInfo p : all) if (p.nodeId != null && p.nodeId.equals(originId)) ordered.add(p);
        for (PeerInfo p : all) if (!ordered.contains(p)) ordered.add(p);
        return ordered;
    }

    public boolean tryDownloadFromPeer(PeerInfo p, Map<String, Object> msg) {
        return downloadFromPeerCode(p, msg) == 0;
    }

    /** Returns 0 success, 1 unreachable, 2 transfer error, 3 reachable but file missing/unauthorized. */
    private int downloadFromPeerCode(PeerInfo p, Map<String, Object> msg) {
        String sn = safeFileName(LdJson.str(msg, "saved_name", ""));
        String fid = LdJson.str(msg, "file_id", sn);
        String msgId = LdJson.str(msg, "id", "");
        if (sn.length() == 0 || sn.contains("..")) return 1;
        long expected = LdJson.lng(msg, "size", 0L);
        String wantSha = LdJson.str(msg, "sha256", "").toLowerCase(Locale.ROOT);
        if (!isSha256Hex(wantSha)) wantSha = "";
        File dest = new File(adapter.filesDir(), sn);
        if (dest.isFile() && (expected <= 0 || dest.length() == expected)) {
            store.putFileRecord(fid, dest.getAbsolutePath(), dest.length(), "local_ready", wantSha);
            setFileState(fid, msgId, "local_ready");
            return 0;
        }
        File dir = adapter.filesDir();
        if (!dir.isDirectory()) dir.mkdirs();
        if (wantSha.length() == 64) {
            Map<String, Object> rec = store.findFileBySha256(wantSha, expected);
            if (rec != null) {
                String srcPath = LdJson.str(rec, "path", "");
                File src = srcPath.length() > 0 ? new File(srcPath) : null;
                if (src != null && src.isFile()) {
                    boolean shaOk = false;
                    try { shaOk = wantSha.equals(NodeUtil.sha256File(src)); } catch (Exception ignore) { }
                    if (shaOk) {
                        File tmp = new File(dir, sn + ".dedup.tmp");
                        FileInputStream in = null;
                        FileOutputStream fos = null;
                        boolean copied = false;
                        try {
                            in = new FileInputStream(src);
                            fos = new FileOutputStream(tmp);
                            byte[] buf = new byte[262144];
                            int n;
                            while ((n = in.read(buf)) != -1) {
                                if (n > 0) fos.write(buf, 0, n);
                            }
                            fos.flush();
                            fos.close(); fos = null;
                            in.close(); in = null;
                            if (dest.exists() && !dest.delete()) throw new IOException("dest delete failed");
                            if (!tmp.renameTo(dest)) throw new IOException("dedup rename failed");
                            copied = true;
                        } catch (Exception ignore) {
                            copied = false;
                        } finally {
                            try { if (in != null) in.close(); } catch (Exception ignored) { }
                            try { if (fos != null) fos.close(); } catch (Exception ignored) { }
                            if (!copied) { try { tmp.delete(); } catch (Exception ignored) { } }
                        }
                        if (copied) {
                            store.putFileRecord(fid, dest.getAbsolutePath(), dest.length(), "local_ready", wantSha);
                            setFileState(fid, msgId, "local_ready");
                            adapter.onFileReady(fid, sn, dest, dest.length());
                            return 0;
                        }
                    }
                }
            }
        }
        File part = new File(dir, sn + "." + fid.substring(0, Math.min(8, fid.length())) + ".part");
        File metaFile = new File(dir, part.getName() + ".meta.json");
        long existing = part.isFile() ? part.length() : 0L;
        if (expected > 0 && existing > expected) { part.delete(); existing = 0L; }
        if (expected > 0 && existing == expected && !metaFile.isFile()) {
            if (wantSha.length() == 64) {
                boolean shaOk = false;
                try { shaOk = wantSha.equals(NodeUtil.sha256File(part)); } catch (Exception ignore) { }
                if (!shaOk) { part.delete(); return 2; }
            }
            if (dest.exists() && !dest.delete()) return 2;
            if (!part.renameTo(dest)) return 2;
            store.putFileRecord(fid, dest.getAbsolutePath(), dest.length(), "local_ready", wantSha);
            setFileState(fid, msgId, "local_ready");
            adapter.onFileReady(fid, sn, dest, dest.length());
            return 0;
        }

        if (expected >= RANGE_CONCURRENT_MIN_BYTES) {
            int parCode = downloadFromPeerParallel(p, fid, sn, msgId, expected, wantSha, part, metaFile, dest);
            if (parCode != -1) {
                return parCode;
            }
        }
        if (metaFile.isFile()) {
            try { metaFile.delete(); } catch (Exception ignored) { }
            try { part.delete(); } catch (Exception ignored) { }
            existing = 0L;
        }

        java.net.Socket sock = null;
        OutputStream out = null;
        try {
            sock = new java.net.Socket();
            try { sock.setReceiveBufferSize(512 * 1024); } catch (Exception ignore) {}
            try {
                sock.connect(new InetSocketAddress(p.host, p.port), SYNC_HTTP_TIMEOUT_MS);
            } catch (Exception connErr) {
                return 1; // peer offline / unreachable
            }
            sock.setSoTimeout(45000);
            sock.setTcpNoDelay(true);
            StringBuilder req = new StringBuilder();
            req.append("GET /files/").append(NodeUtil.urlEncode(sn)).append(" HTTP/1.1\r\n");
            req.append("Host: ").append(p.host).append(':').append(p.port).append("\r\n");
            req.append("X-Group-Key: ").append(groupKey).append("\r\n");
            req.append("Connection: close\r\n");
            if (existing > 0) req.append("Range: bytes=").append(existing).append("-\r\n");
            req.append("\r\n");
            OutputStream so = sock.getOutputStream();
            so.write(req.toString().getBytes(StandardCharsets.ISO_8859_1));
            so.flush();

            InputStream raw = new BufferedInputStream(sock.getInputStream(), 262144);
            String statusLine = readCrLfLine(raw);
            if (statusLine == null || !statusLine.startsWith("HTTP/")) return 2;
            int sp = statusLine.indexOf(' ');
            int status = 0;
            try { status = Integer.parseInt(statusLine.substring(sp + 1, Math.min(statusLine.length(), sp + 4)).trim()); } catch (Exception e) { return 2; }

            Map<String, String> rh = new HashMap<String, String>();
            String line;
            while ((line = readCrLfLine(raw)) != null && line.length() > 0) {
                int c = line.indexOf(':');
                if (c > 0) rh.put(line.substring(0, c).trim().toLowerCase(Locale.ROOT), line.substring(c + 1).trim());
            }
            if (status == 416) {
                if (existing > 0 && expected > 0 && existing == expected) {
                    if (wantSha.length() == 64) {
                        boolean shaOk = false;
                        try { shaOk = wantSha.equals(NodeUtil.sha256File(part)); } catch (Exception ignore) { }
                        if (!shaOk) { part.delete(); return 2; }
                    }
                    if (dest.exists() && !dest.delete()) return 2;
                    if (!part.renameTo(dest)) return 2;
                    store.putFileRecord(fid, dest.getAbsolutePath(), dest.length(), "local_ready", wantSha);
                    setFileState(fid, msgId, "local_ready");
                    adapter.onFileReady(fid, sn, dest, dest.length());
                    return 0;
                }
                return 2;
            }
            if (status == 401 || status == 403 || status == 404) return 3;
            if (status != 200 && status != 206) return 2;

            long bodyToRead = 0L;
            boolean append = false;
            if (status == 206) {
                String cr = rh.get("content-range");
                long crStart, crEnd;
                try {
                    String spec = cr.trim();
                    if (spec.startsWith("bytes")) spec = spec.substring(5).trim();
                    int slash = spec.indexOf('/');
                    int dash = spec.indexOf('-');
                    if (dash < 0 || slash < 0 || slash < dash) return 2;
                    crStart = Long.parseLong(spec.substring(0, dash).trim());
                    crEnd = Long.parseLong(spec.substring(dash + 1, slash).trim());
                    long crTotal = Long.parseLong(spec.substring(slash + 1).trim());
                    if (crTotal > 0 && crEnd >= crTotal) crEnd = crTotal - 1;
                    bodyToRead = crEnd - crStart + 1;
                } catch (Exception e) {
                    return 2;
                }
                if (existing > 0 && crStart == existing) {
                    append = true;
                } else if (crStart == 0) {
                    existing = 0L;
                    append = false;
                } else {
                    return 2;
                }
            } else {
                existing = 0L;
                append = false;
                String cl = rh.get("content-length");
                try { bodyToRead = cl != null ? Long.parseLong(cl.trim()) : -1L; } catch (Exception e) { bodyToRead = -1L; }
            }
            long totalRef = expected > 0 ? expected : (existing + Math.max(0L, bodyToRead));

            out = new FileOutputStream(part, append);
            long written = existing;
            long remaining = bodyToRead > 0 ? bodyToRead : -1L;
            byte[] buf = new byte[262144];
            int lastPct = totalRef > 0 ? (int) (written * 100L / totalRef) : 0;
            boolean eofEarly = false;

            // 速度估算：只累计本次连接新写入的字节，避免断点续传 existing 污染首帧速度
            long startNs = System.nanoTime();
            long sampleStartNs = startNs;
            long sampleBytes = 0L;
            long sessionBytes = 0L;
            double emaBps = -1.0; // 字节/秒，负值表示尚无完整采样窗口

            // 广播节流状态
            long lastEmitNs = startNs;
            boolean hasEmitted = false;
            boolean emittedDone = false;

            final long SAMPLE_MIN_NS = 250000000L;      // 250ms 采样一次瞬时速度
            final long FIRST_SPEED_MIN_NS = 100000000L; // 首个兜底速度至少累计 100ms
            final long EMIT_HEARTBEAT_NS = 300000000L;  // 慢速/大文件心跳间隔 300ms
            final long EMIT_MIN_NS = 100000000L;        // 快速跳变最小间隔 100ms，防刷屏
            final double TAU_SEC = 0.8;                 // 时间常数 0.8s（等效近 1~2s 窗口）

            while (remaining != 0) {
                if (!running) { out.close(); out = null; return 2; }
                int want = remaining < 0 ? buf.length : (int) Math.min((long) buf.length, remaining);
                int n;
                try {
                    n = raw.read(buf, 0, want);
                } catch (java.net.SocketException se) {
                    out.close();
                    out = null;
                    return 2; // connection reset mid-transfer; .part bytes preserved for resume
                }
                if (n < 0) { eofEarly = true; break; }
                if (n == 0) { continue; }
                out.write(buf, 0, n);
                written += n;
                sessionBytes += n;
                sampleBytes += n;
                if (remaining > 0) remaining -= n;

                long nowNs = System.nanoTime();

                // 1) 更新近 1~2 秒平滑速度（独立于广播节流）
                long sampleDtNs = nowNs - sampleStartNs;
                if (sampleDtNs >= SAMPLE_MIN_NS) {
                    if (sampleBytes > 0L) {
                        double dtSec = (double) sampleDtNs / 1000000000.0;
                        double instBps = (double) sampleBytes / dtSec;
                        if (emaBps < 0.0 || dtSec >= 2.0) {
                            // 首窗或卡顿超过 2 秒后直接重置，不残留旧速度
                            emaBps = instBps;
                        } else {
                            double alpha = 1.0 - Math.exp(-dtSec / TAU_SEC);
                            emaBps = alpha * instBps + (1.0 - alpha) * emaBps;
                        }
                    }
                    sampleStartNs = nowNs;
                    sampleBytes = 0L;
                }

                // 2) 广播节流：首帧必发、100% 只发一次、5% 跳变最快 100ms、心跳兜底 300ms
                if (totalRef > 0) {
                    int pct = (int) Math.min(100L, written * 100L / totalRef);
                    boolean isDone = (pct == 100);
                    long sinceEmitNs = nowNs - lastEmitNs;

                    boolean shouldEmit = false;
                    if (isDone && !emittedDone) {
                        shouldEmit = true;
                    } else if (!hasEmitted) {
                        shouldEmit = true;
                    } else if (pct - lastPct >= 5 && sinceEmitNs >= EMIT_MIN_NS) {
                        shouldEmit = true;
                    } else if (sinceEmitNs >= EMIT_HEARTBEAT_NS) {
                        shouldEmit = true;
                    }

                    if (shouldEmit) {
                        long bytesPerSec = 0L;
                        if (emaBps >= 0.0) {
                            bytesPerSec = Math.max(0L, Math.round(emaBps));
                        } else {
                            long totalDtNs = nowNs - startNs;
                            if (sessionBytes > 0L && totalDtNs >= FIRST_SPEED_MIN_NS) {
                                bytesPerSec = Math.max(0L, Math.round(
                                        (double) sessionBytes * 1000000000.0 / (double) totalDtNs
                                ));
                            }
                        }

                        lastPct = pct;
                        lastEmitNs = nowNs;
                        hasEmitted = true;
                        if (isDone) {
                            emittedDone = true;
                        }
                        broadcastUi(mapOf(
                                "type", "recv_progress",
                                "id", msgId,
                                "pct", (long) pct,
                                "bytesPerSec", bytesPerSec
                        ));
                    }
                }
            }
            out.close();
            out = null;
            if (eofEarly) return 2; // peer closed before Content-Length complete; .part kept
            long finalLen = part.length();
            if (expected > 0 && finalLen != expected) return 2;
            if (wantSha.length() == 64) {
                boolean shaOk = false;
                try { shaOk = wantSha.equals(NodeUtil.sha256File(part)); } catch (Exception ignore) { }
                if (!shaOk) { part.delete(); return 2; }
            }
            if (dest.exists() && !dest.delete()) return 2;
            if (!part.renameTo(dest)) return 2;
            store.putFileRecord(fid, dest.getAbsolutePath(), dest.length(), "local_ready", wantSha);
            setFileState(fid, msgId, "local_ready");
            adapter.onFileReady(fid, sn, dest, dest.length());
            return 0;
        } catch (Exception e) {
            return 2;
        } finally {
            try { if (out != null) out.close(); } catch (Exception ignored) { }
            try { if (sock != null) sock.close(); } catch (Exception ignored) { }
        }
    }

    /**
     * Concurrent 2–4 way Range chunked download with FileChannel positional writes and Keep-Alive pool.
     * Returns -1 when peer does not support 206/Accept-Ranges (caller should fall back to single stream).
     */
    private int downloadFromPeerParallel(
            final PeerInfo p,
            final String fid,
            final String sn,
            final String msgId,
            final long expected,
            final String wantSha,
            final File part,
            final File metaFile,
            final File dest) {
        int probe = probeRangeSupport(p, sn, expected);
        if (probe == -1) return -1;
        if (probe != 0) return probe;

        final int workers = expected >= 32L * 1024L * 1024L
                ? RANGE_CONCURRENT_MAX_WORKERS
                : (expected >= 20L * 1024L * 1024L ? 3 : 2);
        final long chunkSize = expected < RANGE_CHUNK_SIZE * workers
                ? Math.max(RANGE_CHUNK_SIZE, (expected + workers - 1L) / workers)
                : RANGE_CHUNK_SIZE;

        final Set<String> doneSet = new HashSet<String>();
        if (metaFile.isFile() && part.isFile() && part.length() == expected) {
            try {
                Map<String, Object> m = LdJson.parseObj(NodeUtil.readUtf8(metaFile));
                long mSize = LdJson.lng(m, "size", 0L);
                String mSha = LdJson.str(m, "sha256", "").toLowerCase(Locale.ROOT);
                if (mSize == expected && mSha.equals(wantSha)) {
                    Object doneObj = m.get("done");
                    if (doneObj instanceof List) {
                        for (Object item : (List<?>) doneObj) {
                            if (item instanceof String) doneSet.add((String) item);
                        }
                    }
                }
            } catch (Exception ignored) {
                doneSet.clear();
            }
        }

        final List<long[]> pending = new ArrayList<long[]>();
        long alreadyBytes = 0L;
        for (long pos = 0L; pos < expected; pos += chunkSize) {
            long end = Math.min(expected - 1L, pos + chunkSize - 1L);
            String key = pos + "-" + end;
            if (doneSet.contains(key)) {
                alreadyBytes += (end - pos + 1L);
            } else {
                pending.add(new long[]{pos, end});
            }
        }

        RandomAccessFile raf = null;
        ExecutorService pool = null;
        try {
            boolean needAlloc = !part.isFile() || part.length() != expected;
            raf = new RandomAccessFile(part, "rw");
            if (needAlloc) {
                raf.setLength(expected);
                doneSet.clear();
                alreadyBytes = 0L;
                pending.clear();
                for (long pos = 0L; pos < expected; pos += chunkSize) {
                    long end = Math.min(expected - 1L, pos + chunkSize - 1L);
                    pending.add(new long[]{pos, end});
                }
            }
            final FileChannel channel = raf.getChannel();
            final Object metaLock = new Object();
            final AtomicLong written = new AtomicLong(alreadyBytes);
            final AtomicLong sessionBytes = new AtomicLong(0L);
            final long startMs = System.currentTimeMillis();
            final AtomicLong lastEmitMs = new AtomicLong(startMs);
            final AtomicLong lastPct = new AtomicLong(expected > 0 ? alreadyBytes * 100L / expected : 0L);

            if (!pending.isEmpty()) {
                int nThreads = Math.min(workers, pending.size());
                pool = Executors.newFixedThreadPool(nThreads, daemonFactory("ld-rng"));
                List<Future<Boolean>> futs = new ArrayList<Future<Boolean>>();
                for (final long[] rng : pending) {
                    futs.add(pool.submit(new Callable<Boolean>() {
                        @Override
                        public Boolean call() {
                            return fetchRangeChunk(
                                    p, sn, msgId, expected, rng[0], rng[1], channel,
                                    metaFile, wantSha, metaLock, doneSet,
                                    written, sessionBytes, startMs, lastEmitMs, lastPct);
                        }
                    }));
                }
                for (Future<Boolean> f : futs) {
                    if (!Boolean.TRUE.equals(f.get())) {
                        return 2;
                    }
                }
            }
            channel.force(false);
            raf.close();
            raf = null;

            if (part.length() != expected) return 2;
            if (wantSha.length() == 64) {
                boolean shaOk = false;
                try { shaOk = wantSha.equals(NodeUtil.sha256File(part)); } catch (Exception ignore) { }
                if (!shaOk) {
                    try { part.delete(); } catch (Exception ignored) { }
                    try { metaFile.delete(); } catch (Exception ignored) { }
                    return 2;
                }
            }
            if (dest.exists() && !dest.delete()) return 2;
            if (!part.renameTo(dest)) return 2;
            try { metaFile.delete(); } catch (Exception ignored) { }
            store.putFileRecord(fid, dest.getAbsolutePath(), dest.length(), "local_ready", wantSha);
            setFileState(fid, msgId, "local_ready");
            adapter.onFileReady(fid, sn, dest, dest.length());
            return 0;
        } catch (Exception e) {
            return 2;
        } finally {
            if (pool != null) pool.shutdownNow();
            if (raf != null) {
                try { raf.close(); } catch (Exception ignored) { }
            }
        }
    }

    private int probeRangeSupport(PeerInfo p, String sn, long expected) {
        for (int attempt = 0; attempt < 2; attempt++) {
            PooledSocket ps = dlConnPool.acquire(p.host, p.port);
            boolean reused = ps != null;
            boolean keepAlive = false;
            try {
                if (!reused) {
                    java.net.Socket s = new java.net.Socket();
                    try { s.setReceiveBufferSize(512 * 1024); } catch (Exception ignore) { }
                    try {
                        s.connect(new InetSocketAddress(p.host, p.port), SYNC_HTTP_TIMEOUT_MS);
                    } catch (Exception connErr) {
                        try { s.close(); } catch (Exception ignored) { }
                        return 1;
                    }
                    s.setSoTimeout(SYNC_HTTP_TIMEOUT_MS);
                    s.setTcpNoDelay(true);
                    ps = new PooledSocket(s, new BufferedInputStream(s.getInputStream(), 262144), s.getOutputStream(), System.currentTimeMillis());
                } else {
                    ps.socket.setSoTimeout(SYNC_HTTP_TIMEOUT_MS);
                }
                StringBuilder req = new StringBuilder();
                req.append("GET /files/").append(NodeUtil.urlEncode(sn)).append(" HTTP/1.1\r\n");
                req.append("Host: ").append(p.host).append(':').append(p.port).append("\r\n");
                req.append("X-Group-Key: ").append(groupKey).append("\r\n");
                req.append("Range: bytes=0-0\r\n");
                req.append("Connection: keep-alive\r\n\r\n");
                ps.out.write(req.toString().getBytes(StandardCharsets.ISO_8859_1));
                ps.out.flush();

                String statusLine = readCrLfLine(ps.in);
                if (statusLine == null || !statusLine.startsWith("HTTP/")) {
                    dlConnPool.release(p.host, p.port, ps, false);
                    if (reused && attempt == 0) continue;
                    return 2;
                }
                int sp = statusLine.indexOf(' ');
                int status = Integer.parseInt(statusLine.substring(sp + 1, Math.min(statusLine.length(), sp + 4)).trim());
                Map<String, String> rh = readHttpHeaders(ps.in);
                long cl = parseHeaderLong(rh.get("content-length"), -1L);
                if (cl > 0L) drainExact(ps.in, cl);
                String connHdr = rh.get("connection");
                keepAlive = cl >= 0L && (connHdr == null || !connHdr.toLowerCase(Locale.US).contains("close"));
                dlConnPool.release(p.host, p.port, ps, keepAlive);

                if (status == 404 || status == 401 || status == 403) return 3;
                if (status != 206) return -1;
                String ar = rh.get("accept-ranges");
                String cr = rh.get("content-range");
                if ((ar == null || !ar.toLowerCase(Locale.US).contains("bytes"))
                        && (cr == null || !cr.toLowerCase(Locale.US).startsWith("bytes "))) {
                    return -1;
                }
                long crTotal = parseTotalLength(cr);
                if (crTotal > 0L && crTotal != expected) return -1;
                return 0;
            } catch (Exception e) {
                dlConnPool.release(p.host, p.port, ps, false);
                if (reused && attempt == 0) continue;
                return 2;
            }
        }
        return -1;
    }

    private boolean fetchRangeChunk(
            PeerInfo p,
            String sn,
            String msgId,
            long expected,
            long start,
            long end,
            FileChannel channel,
            File metaFile,
            String wantSha,
            Object metaLock,
            Set<String> doneSet,
            AtomicLong written,
            AtomicLong sessionBytes,
            long startMs,
            AtomicLong lastEmitMs,
            AtomicLong lastPct) {
        long wantLen = end - start + 1L;
        for (int attempt = 0; attempt < 2; attempt++) {
            if (!running) return false;
            PooledSocket ps = dlConnPool.acquire(p.host, p.port);
            boolean reused = ps != null;
            try {
                if (!reused) {
                    java.net.Socket s = new java.net.Socket();
                    try { s.setReceiveBufferSize(512 * 1024); } catch (Exception ignore) { }
                    s.connect(new InetSocketAddress(p.host, p.port), SYNC_HTTP_TIMEOUT_MS);
                    s.setSoTimeout(45000);
                    s.setTcpNoDelay(true);
                    ps = new PooledSocket(s, new BufferedInputStream(s.getInputStream(), 262144), s.getOutputStream(), System.currentTimeMillis());
                } else {
                    ps.socket.setSoTimeout(45000);
                }
                StringBuilder req = new StringBuilder();
                req.append("GET /files/").append(NodeUtil.urlEncode(sn)).append(" HTTP/1.1\r\n");
                req.append("Host: ").append(p.host).append(':').append(p.port).append("\r\n");
                req.append("X-Group-Key: ").append(groupKey).append("\r\n");
                req.append("Range: bytes=").append(start).append('-').append(end).append("\r\n");
                req.append("Connection: keep-alive\r\n\r\n");
                ps.out.write(req.toString().getBytes(StandardCharsets.ISO_8859_1));
                ps.out.flush();

                String statusLine = readCrLfLine(ps.in);
                if (statusLine == null || !statusLine.startsWith("HTTP/")) {
                    dlConnPool.release(p.host, p.port, ps, false);
                    if (reused && attempt == 0) continue;
                    return false;
                }
                int sp = statusLine.indexOf(' ');
                int status = Integer.parseInt(statusLine.substring(sp + 1, Math.min(statusLine.length(), sp + 4)).trim());
                Map<String, String> rh = readHttpHeaders(ps.in);
                if (status != 206) {
                    dlConnPool.release(p.host, p.port, ps, false);
                    if (reused && attempt == 0) continue;
                    return false;
                }
                byte[] buf = new byte[262144];
                long got = 0L;
                long pos = start;
                while (got < wantLen) {
                    if (!running) {
                        dlConnPool.release(p.host, p.port, ps, false);
                        return false;
                    }
                    int toRead = (int) Math.min(buf.length, wantLen - got);
                    int n = ps.in.read(buf, 0, toRead);
                    if (n < 0) break;
                    if (n == 0) continue;
                    ByteBuffer bb = ByteBuffer.wrap(buf, 0, n);
                    while (bb.hasRemaining()) {
                        pos += channel.write(bb, pos);
                    }
                    got += n;
                    long curW = written.addAndGet(n);
                    long curS = sessionBytes.addAndGet(n);
                    long now = System.currentTimeMillis();
                    int pct = expected > 0 ? (int) Math.min(99L, curW * 100L / expected) : 0;
                    long prevPct = lastPct.get();
                    long prevMs = lastEmitMs.get();
                    if ((pct - prevPct >= 5L || now - prevMs >= 300L) && lastEmitMs.compareAndSet(prevMs, now)) {
                        lastPct.set(pct);
                        long dt = Math.max(1L, now - startMs);
                        long bps = Math.round((curS * 1000.0) / dt);
                        broadcastUi(mapOf("type", "recv_progress", "id", msgId, "pct", (long) pct, "bytesPerSec", bps));
                    }
                }
                if (got != wantLen) {
                    dlConnPool.release(p.host, p.port, ps, false);
                    return false;
                }
                String connHdr = rh.get("connection");
                boolean keepAlive = connHdr == null || !connHdr.toLowerCase(Locale.US).contains("close");
                dlConnPool.release(p.host, p.port, ps, keepAlive);

                synchronized (metaLock) {
                    doneSet.add(start + "-" + end);
                    try {
                        List<String> list = new ArrayList<String>(doneSet);
                        Collections.sort(list);
                        Map<String, Object> m = mapOf("size", expected, "sha256", wantSha, "done", list);
                        NodeUtil.writeAtomic(metaFile, LdJson.stringify(m).getBytes(StandardCharsets.UTF_8), false);
                    } catch (Exception ignored) { }
                }
                return true;
            } catch (Exception e) {
                dlConnPool.release(p.host, p.port, ps, false);
                if (reused && attempt == 0) continue;
                return false;
            }
        }
        return false;
    }

    private static Map<String, String> readHttpHeaders(InputStream in) throws IOException {
        Map<String, String> rh = new HashMap<String, String>();
        String hline;
        while ((hline = readCrLfLine(in)) != null && hline.length() > 0) {
            int col = hline.indexOf(':');
            if (col > 0) {
                rh.put(hline.substring(0, col).trim().toLowerCase(Locale.US), hline.substring(col + 1).trim());
            }
        }
        return rh;
    }

    private static long parseHeaderLong(String s, long def) {
        if (s == null) return def;
        try { return Long.parseLong(s.trim()); } catch (Exception e) { return def; }
    }

    private static void drainExact(InputStream in, long n) throws IOException {
        byte[] skip = new byte[4096];
        long rem = n;
        while (rem > 0L) {
            int r = in.read(skip, 0, (int) Math.min(skip.length, rem));
            if (r < 0) break;
            rem -= r;
        }
    }

    private static boolean isSha256Hex(String s) {
        if (s == null || s.length() != 64) return false;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
        }
        return true;
    }

    private static String readCrLfLine(InputStream in) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream(128);
        int c;
        while ((c = in.read()) != -1) {
            if (c == '\n') {
                byte[] a = b.toByteArray();
                int len = a.length > 0 && a[a.length - 1] == '\r' ? a.length - 1 : a.length;
                return new String(a, 0, len, StandardCharsets.ISO_8859_1);
            }
            b.write(c);
            if (b.size() > 32768) break;
        }
        return b.size() == 0 ? null : b.toString("ISO-8859-1");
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
            if (downloadFromPeerCode(p, msg) == 0) {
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
        long now = System.currentTimeMillis();
        for (Map<String, Object> m : store.listMessages()) {
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            if ("text".equals(type) || sn.length() == 0) continue;
            String fid = LdJson.str(m, "file_id", sn);
            if ("waiting_peer".equals(fileStates.get(fid))) {
                Long due = waitingNextCheckMs.get(fid);
                if (due == null || now >= due) {
                    waitingNextCheckMs.put(fid, now + waitingRetryMs);
                    scheduleAutoFetchForFiles(Collections.singletonList(m));
                }
            }
        }
        // 旧版残留：消息在库里但从未被调度过（无状态）且本地没有 → 补下载，升级后自动收敛
        List<Map<String, Object>> orphan = statelessMissingFiles();
        if (!orphan.isEmpty()) scheduleAutoFetchForFiles(orphan);
    }

    /** 在库、无下载状态、本地又不存在的文件消息（旧版本残留/调度遗漏），每个只会被调度一次（调度后即有状态）。 */
    private List<Map<String, Object>> statelessMissingFiles() {
        List<Map<String, Object>> out = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> m : store.listMessages()) {
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            if ("text".equals(type) || sn.length() == 0) continue;
            String fid = LdJson.str(m, "file_id", sn);
            if (fileStates.get(fid) != null) continue;
            long expected = LdJson.lng(m, "size", 0L);
            File local = adapter.localFile(sn);
            if (local != null && local.isFile() && (expected <= 0 || local.length() == expected)) continue;
            out.add(m);
        }
        return out;
    }

    public void kickSync() {
        if (!running) return;
        enqueueNetTask(new Runnable() {
            @Override public void run() {
                try {
                    for (PeerInfo p : activePeerTargets()) {
                        if (isSelfAddress(p.host, p.port)) continue;
                        try { pullAndPushWithPeer(p); } catch (Exception ignored) { }
                    }
                    retryWaitingFilesNow();
                    broadcastOnlineDevices();
                } catch (Throwable ignored) { }
            }
        });
    }

    /** Peer just came online: retry every waiting file immediately instead of waiting for the 20s timer. */
    public void retryWaitingFilesNow() {        if (!running) return;
        List<Map<String, Object>> todo = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> m : store.listMessages()) {
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            if ("text".equals(type) || sn.length() == 0) continue;
            String fid = LdJson.str(m, "file_id", sn);
            String st = fileStates.get(fid);
            if ("waiting_peer".equals(st) || "queued".equals(st)) {
                waitingNextCheckMs.remove(fid);
                todo.add(m);
            }
        }
        // 无状态的残留文件也立即补（对端上线/收到 push 时不等周期定时器）
        todo.addAll(statelessMissingFiles());
        if (!todo.isEmpty()) scheduleAutoFetchForFiles(todo);
    }

    /** Resume only the newest N missing file messages, so old backlog never becomes a download storm. */
    public void scheduleRecentMissingFiles(int limit) {
        if (limit <= 0) return;
        List<Map<String, Object>> all = store.listMessages();
        List<Map<String, Object>> recent = new ArrayList<Map<String, Object>>();
        for (int i = all.size() - 1; i >= 0 && recent.size() < limit; i--) {
            Map<String, Object> m = all.get(i);
            String type = LdJson.str(m, "type", "text");
            String sn = LdJson.str(m, "saved_name", "");
            if ("text".equals(type) || sn.length() == 0) continue;
            long expected = LdJson.lng(m, "size", 0L);
            File local = adapter.localFile(sn);
            if (local != null && local.isFile() && (expected <= 0 || local.length() == expected)) {
                continue;
            }
            recent.add(m);
        }
        if (!recent.isEmpty()) scheduleAutoFetchForFiles(recent);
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
