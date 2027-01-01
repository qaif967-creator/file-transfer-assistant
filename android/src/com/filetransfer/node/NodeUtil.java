package com.filetransfer.node;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Pure Java 8 utility methods (no Android framework imports, Android API 24+ safe).
 */
public final class NodeUtil {
    /** Single source of truth for the Java node version reported by /api/info. Keep in sync with web/app.js PAGE_VERSION. */
    public static final String APP_VERSION = "1.7.4";
    private static final char[] HEX = "0123456789abcdef".toCharArray();
    private static final String B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    private static final SecureRandom RNG = new SecureRandom();

    private NodeUtil() {
    }

    public static byte[] sha256(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return md.digest(data);
        } catch (Exception e) {
            throw new RuntimeException("SHA-256 unavailable", e);
        }
    }

    public static String sha256Hex(String text) {
        return bytesToHex(sha256(text.getBytes(StandardCharsets.UTF_8)));
    }

    public static String sha256File(java.io.File f) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            FileInputStream in = new FileInputStream(f);
            try {
                byte[] buf = new byte[262144];
                int n;
                while ((n = in.read(buf)) != -1) {
                    if (n > 0) md.update(buf, 0, n);
                }
            } finally {
                try { in.close(); } catch (IOException ignored) { }
            }
            return bytesToHex(md.digest());
        } catch (Exception e) {
            throw new RuntimeException("SHA-256 unavailable", e);
        }
    }

    public static byte[] hmacSha256(byte[] key, byte[] data) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(data);
        } catch (Exception e) {
            throw new RuntimeException("HmacSHA256 unavailable", e);
        }
    }

    public static String hmacSha256Hex(String key, String data) {
        return bytesToHex(hmacSha256(key.getBytes(StandardCharsets.UTF_8), data.getBytes(StandardCharsets.UTF_8)));
    }

    public static String bytesToHex(byte[] data) {
        char[] out = new char[data.length * 2];
        for (int i = 0; i < data.length; i++) {
            int v = data[i] & 0xFF;
            out[i * 2] = HEX[v >>> 4];
            out[i * 2 + 1] = HEX[v & 0x0F];
        }
        return new String(out);
    }

    public static byte[] hexToBytes(String hex) {
        String s = hex.trim();
        if (s.length() % 2 != 0) throw new IllegalArgumentException("odd hex length");
        byte[] out = new byte[s.length() / 2];
        for (int i = 0; i < out.length; i++) {
            int hi = Character.digit(s.charAt(i * 2), 16);
            int lo = Character.digit(s.charAt(i * 2 + 1), 16);
            if (hi < 0 || lo < 0) throw new IllegalArgumentException("invalid hex char");
            out[i] = (byte) ((hi << 4) | lo);
        }
        return out;
    }

    public static String randomHex(int numBytes) {
        byte[] b = new byte[numBytes];
        RNG.nextBytes(b);
        return bytesToHex(b);
    }

    public static boolean constTimeEquals(String a, String b) {
        if (a == null || b == null) return false;
        return MessageDigest.isEqual(a.getBytes(StandardCharsets.UTF_8), b.getBytes(StandardCharsets.UTF_8));
    }

    public static String b64Encode(byte[] data) {
        StringBuilder sb = new StringBuilder((data.length + 2) / 3 * 4);
        int i = 0;
        while (i < data.length) {
            int b0 = data[i++] & 0xFF;
            int b1 = i < data.length ? data[i++] & 0xFF : -1;
            int b2 = i < data.length ? data[i++] & 0xFF : -1;
            sb.append(B64_CHARS.charAt(b0 >>> 2));
            sb.append(B64_CHARS.charAt(((b0 & 3) << 4) | (b1 < 0 ? 0 : b1 >>> 4)));
            sb.append(b1 < 0 ? '=' : B64_CHARS.charAt(((b1 & 15) << 2) | (b2 < 0 ? 0 : b2 >>> 6)));
            sb.append(b2 < 0 ? '=' : B64_CHARS.charAt(b2 & 63));
        }
        return sb.toString();
    }

    public static byte[] b64Decode(String s) {
        String clean = s.replace("\n", "").replace("\r", "").replace(" ", "").replace("-", "+").replace("_", "/");
        ByteArrayOutputStream out = new ByteArrayOutputStream(clean.length() * 3 / 4);
        int buffer = 0, bits = 0;
        for (int i = 0; i < clean.length(); i++) {
            char c = clean.charAt(i);
            if (c == '=') break;
            int v = B64_CHARS.indexOf(c);
            if (v < 0) throw new IllegalArgumentException("invalid base64 char: " + c);
            buffer = (buffer << 6) | v;
            bits += 6;
            if (bits >= 8) {
                bits -= 8;
                out.write((buffer >>> bits) & 0xFF);
            }
        }
        return out.toByteArray();
    }

    public static String urlEncode(String s) {
        try {
            // URL 路径/Content-Disposition 必须用百分号编码：URLEncoder 是表单编码，
            // 会把空格变成 +，服务端按字面 + 找文件导致 404（v1.7.4 手机接收失败根因）。
            return URLEncoder.encode(s == null ? "" : s, "UTF-8").replace("+", "%20");
        } catch (Exception e) {
            return "";
        }
    }

    public static String urlDecode(String s) {
        try {
            return URLDecoder.decode(s == null ? "" : s, "UTF-8");
        } catch (Exception e) {
            return s == null ? "" : s;
        }
    }

    public static String nowDateStr() {
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        f.setTimeZone(TimeZone.getDefault());
        return f.format(new Date());
    }

    public static String nowHmStr() {
        SimpleDateFormat f = new SimpleDateFormat("HH:mm", Locale.US);
        f.setTimeZone(TimeZone.getDefault());
        return f.format(new Date());
    }

    public static byte[] readAllBytes(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[65536];
        int n;
        while ((n = in.read(buf)) != -1) {
            out.write(buf, 0, n);
        }
        return out.toByteArray();
    }

    public static byte[] readBytes(File f) throws IOException {
        FileInputStream in = new FileInputStream(f);
        try {
            return readAllBytes(in);
        } finally {
            try { in.close(); } catch (IOException ignored) { }
        }
    }

    public static String readUtf8(File f) throws IOException {
        return new String(readBytes(f), StandardCharsets.UTF_8);
    }

    public static void writeBytesPlain(File f, byte[] data) throws IOException {
        File parent = f.getParentFile();
        if (parent != null && !parent.isDirectory()) parent.mkdirs();
        FileOutputStream out = new FileOutputStream(f);
        try {
            out.write(data);
            out.flush();
        } finally {
            out.close();
        }
    }

    public static void writeUtf8Plain(File f, String s) throws IOException {
        writeBytesPlain(f, s.getBytes(StandardCharsets.UTF_8));
    }

    /** Validate that a candidate .bak file contains a parseable JSON array. */
    public static boolean isValidJsonArrayFile(File f) {
        if (f == null || !f.isFile() || f.length() == 0) return false;
        try {
            Object o = LdJson.parse(readUtf8(f));
            return o instanceof List;
        } catch (Exception e) {
            return false;
        }
    }

    /** Atomically replace target via temp file + rename; preserve a verified .bak copy first. */
    public static synchronized void writeAtomic(File target, byte[] data, boolean keepBak) throws IOException {
        File parent = target.getParentFile();
        if (parent != null && !parent.isDirectory()) parent.mkdirs();
        File tmp = new File(parent, target.getName() + "." + randomHex(4) + ".tmp");
        FileOutputStream out = new FileOutputStream(tmp);
        try {
            out.write(data);
            out.flush();
            try { out.getFD().sync(); } catch (Exception ignored) { }
        } finally {
            out.close();
        }
        File bak = new File(parent, target.getName() + ".bak");
        if (keepBak && isValidJsonArrayFile(target)) {
            try {
                writeBytesPlain(bak, readBytes(target));
            } catch (IOException ignored) {
            }
        }
        for (int attempt = 0; attempt < 8; attempt++) {
            if (tmp.renameTo(target)) return;
            // Android/Linux rename(2) replaces atomically; Windows needs target removed first.
            if (target.exists() && !target.delete()) {
                try { Thread.sleep(40); } catch (InterruptedException ie) { Thread.currentThread().interrupt(); }
            }
        }
        if (tmp.renameTo(target)) return;
        try { tmp.delete(); } catch (Exception ignored) { }
        throw new IOException("atomic replace failed for " + target.getAbsolutePath());
    }

    /** Read integer pair {w, h} from PNG / GIF / BMP / JPEG headers; {0,0} on failure. */
    public static int[] imageDims(File f) {
        int[] none = new int[]{0, 0};
        try {
            FileInputStream in = new FileInputStream(f);
            try {
                byte[] head = new byte[32];
                int off = 0;
                while (off < 32) {
                    int n = in.read(head, off, 32 - off);
                    if (n < 0) break;
                    off += n;
                }
                if (off >= 24 && (head[0] & 0xFF) == 0x89 && head[1] == 'P' && head[2] == 'N' && head[3] == 'G') {
                    int w = u32be(head, 16), h = u32be(head, 20);
                    return new int[]{w, h};
                }
                if (off >= 10 && head[0] == 'G' && head[1] == 'I' && head[2] == 'F') {
                    int w = (head[6] & 0xFF) | ((head[7] & 0xFF) << 8);
                    int h = (head[8] & 0xFF) | ((head[9] & 0xFF) << 8);
                    return new int[]{w, h};
                }
                if (off >= 26 && head[0] == 'B' && head[1] == 'M') {
                    int w = (head[18] & 0xFF) | ((head[19] & 0xFF) << 8) | ((head[20] & 0xFF) << 16) | ((head[21] & 0xFF) << 24);
                    int h = (head[22] & 0xFF) | ((head[23] & 0xFF) << 8) | ((head[24] & 0xFF) << 16) | ((head[25] & 0xFF) << 24);
                    return new int[]{Math.abs(w), Math.abs(h)};
                }
                if (off >= 2 && (head[0] & 0xFF) == 0xFF && (head[1] & 0xFF) == 0xD8) {
                    PushbackCounter pin = new PushbackCounter(in);
                    while (true) {
                        int b = pin.read();
                        if (b < 0) break;
                        if (b != 0xFF) continue;
                        int marker = pin.read();
                        while (marker == 0xFF) marker = pin.read();
                        if (marker < 0) break;
                        if (marker == 0xD8 || marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7)) continue;
                        if (marker == 0xD9 || marker == 0xDA) break;
                        int lenHi = pin.read(), lenLo = pin.read();
                        if (lenHi < 0 || lenLo < 0) break;
                        int segLen = (lenHi << 8) | lenLo;
                        if (segLen < 2) break;
                        if ((marker >= 0xC0 && marker <= 0xC3) || (marker >= 0xC5 && marker <= 0xC7)
                                || (marker >= 0xC9 && marker <= 0xCB) || (marker >= 0xCD && marker <= 0xCF)) {
                            pin.read(); // precision byte
                            int hHi = pin.read(), hLo = pin.read();
                            int wHi = pin.read(), wLo = pin.read();
                            if (hHi < 0 || hLo < 0 || wHi < 0 || wLo < 0) break;
                            int h = (hHi << 8) | hLo, w = (wHi << 8) | wLo;
                            if (w > 0 && h > 0) return new int[]{w, h};
                            break;
                        }
                        long skipped = 0;
                        while (skipped < segLen - 2) {
                            long s = in.skip(segLen - 2 - skipped);
                            if (s <= 0) { if (pin.read() < 0) break; s = 1; }
                            skipped += s;
                        }
                    }
                }
            } finally {
                try { in.close(); } catch (IOException ignored) { }
            }
        } catch (Exception ignored) {
        }
        return none;
    }

    private static int u32be(byte[] b, int p) {
        return ((b[p] & 0xFF) << 24) | ((b[p + 1] & 0xFF) << 16) | ((b[p + 2] & 0xFF) << 8) | (b[p + 3] & 0xFF);
    }

    private static final class PushbackCounter {
        private final InputStream in;
        PushbackCounter(InputStream in) { this.in = in; }
        int read() throws IOException { return in.read(); }
    }
}
