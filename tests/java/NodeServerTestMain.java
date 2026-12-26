import com.filetransfer.node.NodeFileAdapter;
import com.filetransfer.node.PeerNodeEngine;
import com.filetransfer.node.PeerStore;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * Test-only JVM launcher for pure Java PeerNodeEngine (never packaged into APK).
 * Protocol: prints single line "READY|<port>|<nodeId>|<groupKey>" on stdout, then serves until stdin EOF.
 */
public class NodeServerTestMain {
    public static void main(final String[] args) throws Exception {
        final File dataDir = new File(args[0]);
        dataDir.mkdirs();
        int preferredPort = Integer.parseInt(args[1]);
        String gk = args[2].equals("-") ? null : args[2];
        String nodeName = args[3];
        int udpPort = Integer.parseInt(args[4]);
        final File webDir = new File(args[5]);

        final File filesDir = new File(dataDir, "files");
        filesDir.mkdirs();

        NodeFileAdapter adapter = new NodeFileAdapter() {
            @Override public File filesDir() {
                if (!filesDir.isDirectory()) filesDir.mkdirs();
                return filesDir;
            }

            @Override public String saveUpload(String originalName, InputStream in) throws java.io.IOException {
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
                    byte[] buf = new byte[65536];
                    int n;
                    while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
                    out.flush();
                } finally {
                    out.close();
                }
                if (target.exists()) target.delete();
                if (!part.renameTo(target)) throw new java.io.IOException("rename failed");
                return target.getName();
            }

            @Override public File localFile(String savedName) {
                if (savedName == null) return null;
                String n = new File(savedName).getName();
                File f = new File(filesDir, n);
                return f.isFile() ? f : null;
            }

            @Override public InputStream openWebAsset(String name) throws java.io.IOException {
                if (!name.equals("index.html") && !name.equals("app.css") && !name.equals("app.js")) return null;
                File f = new File(webDir, name);
                if (!f.isFile()) return null;
                return new FileInputStream(f);
            }

            @Override public void onFileReady(String fileId, String savedName, File localFile, long size) {
            }

            @Override public void onProgress(String msgId, int pct) {
            }
        };

        final PeerNodeEngine engine = new PeerNodeEngine(dataDir, adapter, gk, nodeName);
        engine.setDiscoveryConfig(udpPort >= 0, udpPort);
        if (args.length > 6 && "fastRetry".equals(args[6])) {
            engine.setFileRetryTimings(800L, 200L);
        }
        int bound = engine.start(preferredPort);
        System.out.println("READY|" + bound + "|" + engine.getNodeId() + "|" + engine.getGroupKey());
        System.out.flush();

        Runtime.getRuntime().addShutdownHook(new Thread(new Runnable() {
            @Override public void run() { engine.stop(); }
        }));

        // Block reading stdin; when parent closes pipe (or dies), read returns -1 and JVM exits cleanly.
        byte[] tmp = new byte[256];
        while (true) {
            int n = System.in.read(tmp);
            if (n < 0) break;
        }
        engine.stop();
        System.exit(0);
    }
}
