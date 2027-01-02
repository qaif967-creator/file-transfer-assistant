import com.filetransfer.node.NodeFileAdapter;
import com.filetransfer.node.NodeUtil;
import com.filetransfer.node.PeerNodeEngine;
import com.filetransfer.node.PeerStore;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * T-014: ①urlEncode 必须是路径安全的百分号编码（空格→%20，+→%2B）；
 * ②旧版残留的"在库但无下载状态"文件，retryWaitingFilesNow 必须补下载，
 *    且含空格/加号/中文的文件名能真实下载成功、字节数一致。
 * args: rootDir webDir javaPort pyPort pyNodeId savedName expectedSize
 */
public class NodeFileFixMain {
    private static NodeFileAdapter adapterFor(final File filesDir, final File webDir) {
        return new NodeFileAdapter() {
            @Override public File filesDir() { filesDir.mkdirs(); return filesDir; }
            @Override public String saveUpload(String originalName, InputStream in) throws java.io.IOException {
                String n = new File(originalName).getName();
                File t = new File(filesDir, n);
                FileOutputStream o = new FileOutputStream(t);
                byte[] b = new byte[8192]; int r;
                while ((r = in.read(b)) != -1) o.write(b, 0, r);
                o.close();
                return n;
            }
            @Override public File localFile(String savedName) {
                File f = new File(filesDir, new File(savedName).getName());
                return f.isFile() ? f : null;
            }
            @Override public InputStream openWebAsset(String name) throws java.io.IOException {
                File f = new File(webDir, name);
                return f.isFile() ? new FileInputStream(f) : null;
            }
            @Override public void onFileReady(String fileId, String savedName, File localFile, long size) { }
            @Override public void onProgress(String msgId, int pct) { }
        };
    }

    private static String httpGet(int port, String path) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://127.0.0.1:" + port + path).openConnection();
            c.setConnectTimeout(3000);
            c.setReadTimeout(5000);
            InputStream in = c.getInputStream();
            byte[] buf = new byte[65536];
            int n = 0, r;
            while (n < buf.length && (r = in.read(buf, n, buf.length - n)) > 0) n += r;
            in.close();
            return new String(buf, 0, n, StandardCharsets.UTF_8);
        } catch (Exception e) {
            return "";
        } finally {
            if (c != null) c.disconnect();
        }
    }

    public static void main(String[] args) throws Exception {
        // ---- A) 编码单元断言 ----
        String enc = NodeUtil.urlEncode("a b+c.apk");
        if (!"a%20b%2Bc.apk".equals(enc)) throw new RuntimeException("urlEncode space/plus wrong: " + enc);
        String enc2 = NodeUtil.urlEncode("LinkDrop_v1.7.4_Android (3).apk");
        if (enc2.contains("+") || !enc2.contains("%20")) throw new RuntimeException("urlEncode not path-safe: " + enc2);
        String enc3 = NodeUtil.urlEncode("测试.apk");
        if (!enc3.startsWith("%E6%B5%8B%E8%AF%95")) throw new RuntimeException("urlEncode chinese wrong: " + enc3);
        System.out.println("OK urlEncode path-safe (space=%20 plus=%2B chinese percent-encoded)");

        // ---- B) 残留无状态文件补下载 + 空格/加号/中文文件名真实下载 ----
        File root = new File(args[0]);
        File webDir = new File(args[1]);
        int javaPort = Integer.parseInt(args[2]);
        int pyPort = Integer.parseInt(args[3]);
        String pyNodeId = args[4];
        String savedName = args[5];
        long expectedSize = Long.parseLong(args[6]);

        File dataDir = new File(root, "node");
        File filesDir = new File(dataDir, "files");
        PeerNodeEngine e = new PeerNodeEngine(dataDir, adapterFor(filesDir, webDir), null, "手机");
        e.setDiscoveryConfig(false, -1);
        e.start(javaPort, "127.0.0.1");

        // 注册电脑为对端（只注册，不触发任何文件调度）
        PeerNodeEngine.PeerInfo p = new PeerNodeEngine.PeerInfo();
        p.nodeId = pyNodeId;
        p.host = "127.0.0.1";
        p.port = pyPort;
        p.name = "电脑";
        p.platform = "windows";
        p.lastSeenMs = System.currentTimeMillis();
        e.registerPeer(p);

        // 模拟旧版残留：消息直接进库，绕过 push/pull 的调度钩子 → 无下载状态
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("id", "t014-orphan-msg");
        m.put("type", "file");
        m.put("file_id", "t014orphanfid0001");
        m.put("saved_name", savedName);
        m.put("filename", savedName);
        m.put("size", expectedSize);
        m.put("sender_id", "pc");
        m.put("device_name", "电脑");
        m.put("origin_id", pyNodeId);
        m.put("lamport", 5L);
        m.put("ts", System.currentTimeMillis() / 1000L);
        List<Map<String, Object>> msgs = new ArrayList<Map<String, Object>>();
        msgs.add(m);
        PeerStore.MergeResult res = e.getStore().mergeBatch(msgs, Collections.<String>emptyList(), Collections.<Map<String, Object>>emptyList());
        if (res.addedMsgs.isEmpty()) throw new RuntimeException("orphan message not merged");
        String statesBefore = httpGet(javaPort, "/api/file_states");
        if (statesBefore.contains("t014orphanfid0001")) throw new RuntimeException("orphan should have NO state before retry: " + statesBefore);

        // 修复点：立即重试必须把无状态残留文件补上
        e.retryWaitingFilesNow();
        boolean ready = false;
        long deadline = System.currentTimeMillis() + 25000;
        while (System.currentTimeMillis() < deadline) {
            String states = httpGet(javaPort, "/api/file_states");
            if (states.contains("\"t014orphanfid0001\":\"local_ready\"")) { ready = true; break; }
            Thread.sleep(300);
        }
        if (!ready) throw new RuntimeException("orphan file not auto-fetched, states=" + httpGet(javaPort, "/api/file_states"));
        File local = new File(filesDir, savedName);
        if (!local.isFile() || local.length() != expectedSize) {
            throw new RuntimeException("downloaded file missing/size mismatch: " + local + " len=" + (local.isFile() ? local.length() : -1) + " want=" + expectedSize);
        }
        System.out.println("OK orphan file auto-fetched with space/plus/chinese name, bytes exact");
        e.stop();
    }
}
