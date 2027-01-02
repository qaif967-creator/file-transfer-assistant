import com.filetransfer.node.NodeFileAdapter;
import com.filetransfer.node.PeerNodeEngine;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * Standalone JVM cluster peer launcher (self-contained, pure Java node core).
 * args: <dataDir> <preferredPort> <groupKey|-> <nodeName> <udpPort|-1> <webDir> [optionsCSV]
 * optionsCSV supports: fastRetry, seed=host:port, seed2=host:port (all "seed=..." entries parsed)
 */
public class ClusterNodeMain {
    public static void main(String[] args) throws Exception {
        final File dataDir = new File(args[0]);
        dataDir.mkdirs();
        int preferredPort = Integer.parseInt(args[1]);
        String gk = args[2].equals("-") ? null : args[2];
        String nodeName = args[3];
        int udpPort = Integer.parseInt(args[4]);
        final File webDir = new File(args[5]);
        String options = args.length > 6 ? args[6] : "";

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
                File f = new File(filesDir, new File(savedName).getName());
                return f.isFile() ? f : null;
            }

            @Override public InputStream openWebAsset(String name) throws java.io.IOException {
                if (!name.equals("index.html") && !name.equals("app.css") && !name.equals("app.js")) return null;
                File f = new File(webDir, name);
                return f.isFile() ? new FileInputStream(f) : null;
            }

            @Override public void onFileReady(String fileId, String savedName, File localFile, long size) {
            }

            @Override public void onProgress(String msgId, int pct) {
            }
        };

        final PeerNodeEngine engine = new PeerNodeEngine(dataDir, adapter, gk, nodeName);
        engine.setDiscoveryConfig(udpPort >= 0, udpPort);
        for (String opt : options.split(",")) {
            String o = opt.trim();
            if (o.equals("fastRetry")) engine.setFileRetryTimings(800L, 200L);
            else if (o.startsWith("seed=") && o.indexOf(':') > 5) {
                String hp = o.substring(5);
                String h = hp.substring(0, hp.lastIndexOf(':'));
                int p = Integer.parseInt(hp.substring(hp.lastIndexOf(':') + 1));
                engine.addSeed(h, p);
            }
        }
        int bound = engine.start(preferredPort);
        System.out.println("READY|" + bound + "|" + engine.getNodeId() + "|" + engine.getGroupKey());
        System.out.flush();

        Runtime.getRuntime().addShutdownHook(new Thread(new Runnable() {
            @Override public void run() { engine.stop(); }
        }));

        byte[] tmp = new byte[256];
        while (true) {
            int n = System.in.read(tmp);
            if (n < 0) break;
        }
        engine.stop();
        System.exit(0);
    }
}
