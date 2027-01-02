package com.filetransfer.app;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.Environment;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import android.webkit.MimeTypeMap;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;

/**
 * 把本机文件以 content:// 的形式安全地交给系统其他应用打开。
 * Android 7.0 以后不能直接传 file://，所以需要这个 Provider。
 *
 * 支持两类文件：
 *  1) 应用缓存目录（安装器兜底用）
 *  2) 系统公共目录下的「文件传输助手」文件夹（图片 / 下载），以及常见公共目录
 */
public class DownloadProvider extends ContentProvider {

    static final String AUTHORITY = "com.filetransfer.app.files";
    private static final String DIR = "ft_open";

    static File rootDir(Context ctx) {
        File dir = new File(ctx.getCacheDir(), DIR);
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        return dir;
    }

    static Uri uriFor(File file) {
        return new Uri.Builder()
                .scheme("content")
                .authority(AUTHORITY)
                .appendPath("open")
                .appendQueryParameter("p", file.getAbsolutePath())
                .build();
    }

    private File resolve(Uri uri) throws FileNotFoundException {
        String p = uri.getQueryParameter("p");
        if (p == null || p.length() == 0) {
            // 兼容旧格式：content://authority/<文件名>，取缓存目录
            String name = uri.getLastPathSegment();
            if (name == null || name.length() == 0) {
                throw new FileNotFoundException("缺少文件名");
            }
            File f = new File(rootDir(getContext()), new File(name).getName());
            if (!f.exists()) {
                throw new FileNotFoundException(name);
            }
            return f;
        }
        File f = new File(p);
        try {
            f = f.getCanonicalFile();
        } catch (IOException e) {
            throw new FileNotFoundException(p);
        }
        if (!f.exists()) {
            throw new FileNotFoundException(p);
        }
        if (!isAllowed(f)) {
            throw new FileNotFoundException("不允许访问该路径");
        }
        return f;
    }

    /** 只放行缓存目录和系统公共目录，防止目录穿越 */
    private boolean isAllowed(File f) {
        Context ctx = getContext();
        String path = f.getAbsolutePath();
        String[] roots = {
                rootDir(ctx).getAbsolutePath(),
                pub(Environment.DIRECTORY_PICTURES),
                pub(Environment.DIRECTORY_DOWNLOADS),
                pub(Environment.DIRECTORY_MOVIES),
                pub(Environment.DIRECTORY_DCIM),
        };
        for (String r : roots) {
            if (path.startsWith(r + "/")) {
                return true;
            }
        }
        return false;
    }

    private String pub(String type) {
        try {
            return Environment.getExternalStoragePublicDirectory(type).getAbsolutePath();
        } catch (Exception e) {
            return "/__none__";
        }
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        File file = resolve(uri);
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection,
                        String[] selectionArgs, String sortOrder) {
        File file;
        try {
            file = resolve(uri);
        } catch (FileNotFoundException e) {
            return null;
        }
        String[] cols = {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
        MatrixCursor cursor = new MatrixCursor(cols, 1);
        cursor.addRow(new Object[]{file.getName(), file.length()});
        return cursor;
    }

    @Override
    public String getType(Uri uri) {
        String name;
        try {
            name = resolve(uri).getName();
        } catch (Exception e) {
            name = uri.getLastPathSegment();
        }
        if (name == null) {
            return "application/octet-stream";
        }
        int dot = name.lastIndexOf('.');
        if (dot < 0 || dot == name.length() - 1) {
            return "application/octet-stream";
        }
        String ext = name.substring(dot + 1).toLowerCase();
        if ("apk".equals(ext)) {
            // 安装器按这个 MIME 认安装包，MimeTypeMap 在部分机型上返回不到
            return "application/vnd.android.package-archive";
        }
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return mime != null ? mime : "application/octet-stream";
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        throw new UnsupportedOperationException();
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException();
    }
}
