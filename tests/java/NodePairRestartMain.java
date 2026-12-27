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

/**
 * T-013: pair once, then restart the phone-side engine from the same data dir.
 * The persisted group key + saved PC seed must auto-sync new messages WITHOUT another QR scan.
 */
public class NodePairRestartMain {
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

    private static String readText(File f) throws Exception {
        FileInputStream in = new FileInputStream(f);
        try {
            byte[] buf = new byte[(int) f.length()];
            int n = 0, r;
            while (n < buf.length && (r = in.read(buf, n, buf.length - n)) > 0) n += r;
            return new String(buf, 0, n, StandardCharsets.UTF_8);
        } finally {
            in.close();
        }
    }

    private static String getHistory(int port) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://127.0.0.1:" + port + "/api/history").openConnection();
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
        File root = new File(args[0]);
        File webDir = new File(args[1]);
        int portA = Integer.parseInt(args[2]);
        int portB = Integer.parseInt(args[3]);
        File aDir = new File(root, "A");
        File bDir = new File(root, "B");

        PeerNodeEngine a = new PeerNodeEngine(aDir, adapterFor(new File(aDir, "files"), webDir), null, "电脑");
        a.setDiscoveryConfig(false, -1);
        int pa = a.start(portA, "127.0.0.1");
        PeerNodeEngine b = new PeerNodeEngine(bDir, adapterFor(new File(bDir, "files"), webDir), null, "手机");
        b.setDiscoveryConfig(false, -1);
        int pb = b.start(portB, "127.0.0.1");

        String r = b.joinByInvite(a.createInvite("127.0.0.1", pa));
        if (!"ok".equals(r)) throw new RuntimeException("joinByInvite failed: " + r);
        String gk = b.getGroupKey();
        if (!gk.equals(a.getGroupKey())) throw new RuntimeException("group key mismatch after pair");
        String conf = readText(new File(bDir, "node_config.json"));
        if (!conf.contains("127.0.0.1:" + pa)) throw new RuntimeException("PC seed not persisted: " + conf);

        // Phone process killed/restarted: same on-disk config only, no new invite.
        b.stop();
        Thread.sleep(300);
        a.sendLocalText("手机重启期间电脑发的消息", "ua", "电脑");
        b = new PeerNodeEngine(bDir, adapterFor(new File(bDir, "files"), webDir), null, "手机");
        b.setDiscoveryConfig(false, -1);
        b.start(portB, "127.0.0.1");
        if (!gk.equals(b.getGroupKey())) throw new RuntimeException("group key lost across restart");

        boolean synced = false;
        long deadline = System.currentTimeMillis() + 20000;
        while (System.currentTimeMillis() < deadline) {
            String hist = getHistory(portB);
            if (hist.contains("手机重启期间电脑发的消息")) { synced = true; break; }
            Thread.sleep(300);
        }
        if (!synced) throw new RuntimeException("restarted phone node did not auto-sync from saved seed");
        System.out.println("OK restarted node auto-synced without re-pairing");
        b.stop();
        a.stop();
    }
}
