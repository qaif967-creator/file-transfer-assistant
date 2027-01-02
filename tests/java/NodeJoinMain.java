import com.filetransfer.node.NodeFileAdapter;
import com.filetransfer.node.PeerNodeEngine;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Map;

/**
 * Pure-JVM test (runs WITHOUT android.jar on classpath) verifying:
 * 1) Two PeerNodeEngine nodes self-host independently without Android framework.
 * 2) B.joinByInvite(A_invite) adopts A's group_key and pulls A's history while B keeps serving its own local node port.
 */
public class NodeJoinMain {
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

    public static void main(String[] args) throws Exception {
        File root = new File(args[0]);
        File webDir = new File(args[1]);
        PeerNodeEngine a = new PeerNodeEngine(new File(root, "A"), adapterFor(new File(root, "A/files"), webDir), null, "节点甲");
        PeerNodeEngine b = new PeerNodeEngine(new File(root, "B"), adapterFor(new File(root, "B/files"), webDir), null, "节点乙");
        a.setDiscoveryConfig(false, -1);
        b.setDiscoveryConfig(false, -1);
        int pa = a.start(21001, "127.0.0.1");
        int pb = b.start(21101, "127.0.0.1");
        try {
            a.sendLocalText("甲加入前的历史消息", "ua", "节点甲");
            Map<String, Object> inv = a.createInvite("127.0.0.1", pa);
            String r = b.joinByInvite(inv);
            Thread.sleep(800);
            boolean bHasMsg = b.getStore().listMessages().size() == 1;
            // Also check HTTP self-host of B serves index & B's own history independently
            HttpURLConnection c = (HttpURLConnection) new URL("http://127.0.0.1:" + b.getPort() + "/api/history").openConnection();
            c.setConnectTimeout(3000); c.setReadTimeout(3000);
            int code = c.getResponseCode();
            byte[] body = new byte[8192];
            int n = c.getInputStream().read(body);
            String histJson = new String(body, 0, Math.max(0, n), StandardCharsets.UTF_8);
            boolean ok = "ok".equals(r) && a.getGroupKey().equals(b.getGroupKey()) && bHasMsg
                    && pb != pa && code == 200 && histJson.contains("甲加入前的历史消息");
            System.out.println("RESULT|" + (ok ? "PASS" : "FAIL") + "|" + r + "|gkMatch=" + a.getGroupKey().equals(b.getGroupKey())
                    + "|bCount=" + b.getStore().listMessages().size() + "|http=" + code);
            System.out.flush();
            System.exit(ok ? 0 : 1);
        } finally {
            a.stop();
            b.stop();
        }
    }
}
