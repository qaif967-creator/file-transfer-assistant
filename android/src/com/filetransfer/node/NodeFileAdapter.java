package com.filetransfer.node;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;

/**
 * Bridge between the pure-Java node core and platform storage (PC filesystem or Android storage).
 * Implementations must not expose Android classes in method signatures so the core stays JVM-testable.
 */
public interface NodeFileAdapter {

    /** Local directory holding cached / downloaded file bodies (<saved_name>). */
    File filesDir();

    /** Upload original stream into local storage, returning the unique saved_name assigned on disk. */
    String saveUpload(String originalName, InputStream in) throws IOException;

    /** Move/promote an already-uploaded temp file into local storage without double-copying when possible. */
    default String saveUploadFile(String originalName, File tmpFile) throws IOException {
        FileInputStream fis = new FileInputStream(tmpFile);
        try {
            return saveUpload(originalName, fis);
        } finally {
            fis.close();
        }
    }

    /** Return a local File for saved_name if already present locally, else null. */
    File localFile(String savedName);

    /** Open a web static resource: name is "index.html", "app.css" or "app.js". Null if missing. */
    InputStream openWebAsset(String name) throws IOException;

    /** Notification that a file_id finished downloading and is locally ready. */
    void onFileReady(String fileId, String savedName, File localFile, long size);

    /** Notification for download progress (0..100) of a message id. */
    void onProgress(String msgId, int pct);
}
