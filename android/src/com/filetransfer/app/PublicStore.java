package com.filetransfer.app;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.SharedPreferences;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.webkit.MimeTypeMap;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

/**
 * v1.7.2: single native export path for files received by the peer node.
 *
 * The node engine downloads into its private cache (so it can also serve the file to
 * other peers), and this class immediately publishes a copy into the user-visible
 * gallery / Download folder with the exact same MediaStore atomic strategy the
 * original direct-transfer build used.
 */
final class PublicStore {
    static final String PREF = "filetransfer";
    static final String KEY_RECEIVED_MAP = "received_map";
    static final String DIR_NAME = "LinkDrop";

    private static final Set<String> IMAGE_EXTS = new HashSet<String>(Arrays.asList(
            "jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "avif"));
    private static final Set<String> VIDEO_EXTS = new HashSet<String>(Arrays.asList(
            "mp4", "webm", "mov", "mkv", "avi", "m4v", "3gp", "ts"));

    private PublicStore() {
    }

    static String kindForName(String name) {
        String ext = extOf(name);
        if (IMAGE_EXTS.contains(ext)) return "image";
        if (VIDEO_EXTS.contains(ext)) return "video";
        return "file";
    }

    static String relativePathFor(String kind) {
        if ("image".equals(kind) || "video".equals(kind)) {
            return Environment.DIRECTORY_PICTURES + "/" + DIR_NAME;
        }
        return Environment.DIRECTORY_DOWNLOADS + "/" + DIR_NAME;
    }

    static Uri collectionFor(String kind) {
        if ("image".equals(kind)) return MediaStore.Images.Media.EXTERNAL_CONTENT_URI;
        if ("video".equals(kind)) return MediaStore.Video.Media.EXTERNAL_CONTENT_URI;
        return MediaStore.Downloads.EXTERNAL_CONTENT_URI;
    }

    static String mimeForName(String name) {
        String ext = extOf(name);
        if ("apk".equals(ext)) return "application/vnd.android.package-archive";
        if ("doc".equals(ext)) return "application/msword";
        if ("docx".equals(ext)) return "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
        if ("xls".equals(ext)) return "application/vnd.ms-excel";
        if ("xlsx".equals(ext)) return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
        if ("ppt".equals(ext)) return "application/vnd.ms-powerpoint";
        if ("pptx".equals(ext)) return "application/vnd.openxmlformats-officedocument.presentationml.presentation";
        if ("pdf".equals(ext)) return "application/pdf";
        if ("txt".equals(ext) || "log".equals(ext) || "md".equals(ext)) return "text/plain";
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return mime != null ? mime : "*/*";
    }

    /** True when this message id was already published successfully before. */
    static boolean isExported(Context ctx, String msgId, long size) {
        if (msgId == null || msgId.length() == 0) return false;
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE);
            JSONObject map = new JSONObject(prefs.getString(KEY_RECEIVED_MAP, "{}"));
            JSONObject item = map.optJSONObject(msgId);
            if (item == null) return false;
            long saved = item.optLong("size", 0L);
            if (size > 0 && saved > 0 && saved != size) return false;
            return item.optString("uri", "").length() > 0;
        } catch (Exception ignored) {
            return false;
        }
    }

    /**
     * Copy a downloaded private file into the public gallery / Download folder.
     * Returns the public content URI, or null when this message was already exported.
     */
    static Uri export(Context ctx, File src, String displayName, String kind,
                      String msgId, long size) throws IOException {
        if (ctx == null || src == null || !src.isFile()) {
            throw new IOException("source missing");
        }
        String name = (displayName == null || displayName.length() == 0) ? src.getName() : displayName;
        long realSize = size > 0 ? size : src.length();
        if (isExported(ctx, msgId, realSize)) return null;
        Uri uri;
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                uri = exportMediaStore(ctx, src, name, kind);
            } else {
                uri = exportLegacy(ctx, src, name, kind);
            }
        } catch (IOException e) {
            throw e;
        } catch (Exception e) {
            throw new IOException(e);
        }
        if (uri != null) remember(ctx, msgId, uri, realSize, name, kind);
        return uri;
    }

    private static Uri exportMediaStore(Context ctx, File src, String displayName, String kind) throws IOException {
        ContentResolver resolver = ctx.getContentResolver();
        ContentValues cv = new ContentValues();
        cv.put(MediaStore.MediaColumns.DISPLAY_NAME, displayName);
        cv.put(MediaStore.MediaColumns.MIME_TYPE, mimeForName(displayName));
        cv.put(MediaStore.MediaColumns.RELATIVE_PATH, relativePathFor(kind));
        cv.put(MediaStore.MediaColumns.IS_PENDING, 1);
        Uri target = resolver.insert(collectionFor(kind), cv);
        if (target == null) throw new IOException("cannot create public file");
        OutputStream out = null;
        try {
            out = resolver.openOutputStream(target);
            if (out == null) throw new IOException("cannot open public file");
            copy(src, out);
            out.close();
            out = null;
            ContentValues done = new ContentValues();
            done.put(MediaStore.MediaColumns.IS_PENDING, 0);
            if (resolver.update(target, done, null, null) <= 0) {
                throw new IOException("cannot publish public file");
            }
            return target;
        } catch (Exception e) {
            try {
                resolver.delete(target, null, null);
            } catch (Exception ignored) {
            }
            if (e instanceof IOException) throw (IOException) e;
            throw new IOException(e);
        } finally {
            try {
                if (out != null) out.close();
            } catch (Exception ignored) {
            }
        }
    }

    private static Uri exportLegacy(Context ctx, File src, String displayName, String kind) throws IOException {
        File baseDir = Environment.getExternalStoragePublicDirectory(
                ("image".equals(kind) || "video".equals(kind))
                        ? Environment.DIRECTORY_PICTURES : Environment.DIRECTORY_DOWNLOADS);
        File dir = new File(baseDir, DIR_NAME);
        if (!dir.isDirectory() && !dir.mkdirs()) {
            throw new IOException("cannot create public directory");
        }
        File target = uniqueFile(dir, displayName);
        File part = new File(dir, target.getName() + ".part");
        FileOutputStream out = null;
        try {
            out = new FileOutputStream(part);
            copy(src, out);
            out.close();
            out = null;
            if (!part.renameTo(target)) throw new IOException("cannot publish public file");
            MediaScannerConnection.scanFile(ctx,
                    new String[]{target.getAbsolutePath()},
                    new String[]{mimeForName(displayName)}, null);
            return DownloadProvider.uriFor(target);
        } finally {
            try {
                if (out != null) out.close();
            } catch (Exception ignored) {
            }
            if (part.exists() && !target.exists()) {
                //noinspection ResultOfMethodCallIgnored
                part.delete();
            }
        }
    }

    private static File uniqueFile(File dir, String displayName) {
        File candidate = new File(dir, displayName);
        if (!candidate.exists()) return candidate;
        String stem = displayName;
        String ext = "";
        int dot = displayName.lastIndexOf('.');
        if (dot > 0) {
            stem = displayName.substring(0, dot);
            ext = displayName.substring(dot);
        }
        for (int i = 1; i < 100000; i++) {
            candidate = new File(dir, stem + " (" + i + ")" + ext);
            if (!candidate.exists()) return candidate;
        }
        return new File(dir, System.currentTimeMillis() + "-" + displayName);
    }

    private static void copy(File src, OutputStream out) throws IOException {
        InputStream in = null;
        try {
            in = new FileInputStream(src);
            byte[] buf = new byte[256 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            out.flush();
        } finally {
            try {
                if (in != null) in.close();
            } catch (Exception ignored) {
            }
        }
    }

    /** Same persistence format as MainActivity.rememberReceived, so both sides share open-by-msgId. */
    private static void remember(Context ctx, String msgId, Uri uri, long size,
                                 String displayName, String kind) {
        if (msgId == null || msgId.length() == 0 || uri == null) return;
        try {
            SharedPreferences prefs = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE);
            JSONObject map = new JSONObject(prefs.getString(KEY_RECEIVED_MAP, "{}"));
            JSONObject item = new JSONObject();
            item.put("uri", uri.toString());
            item.put("size", size);
            item.put("name", displayName == null ? "" : displayName);
            item.put("kind", kind == null ? "file" : kind);
            map.put(msgId, item);
            prefs.edit().putString(KEY_RECEIVED_MAP, map.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    private static String extOf(String name) {
        if (name == null) return "";
        int dot = name.lastIndexOf('.');
        if (dot < 0 || dot >= name.length() - 1) return "";
        return name.substring(dot + 1).toLowerCase(Locale.ROOT);
    }
}
