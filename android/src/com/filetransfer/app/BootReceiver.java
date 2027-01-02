package com.filetransfer.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

/**
 * v1.7.4: keep the already-paired device circle alive across phone reboot / app update.
 * The persisted group_key + saved seeds are reloaded, so no QR scan is needed again.
 */
public class BootReceiver extends BroadcastReceiver {
    private static final String TAG = "LinkDropBoot";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (context == null || intent == null) return;
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }
        try {
            AndroidNodeRuntime.get(context).ensureStarted(null);
            NodeService.start(context);
            Log.i(TAG, "node/service restarted after " + action);
        } catch (Throwable t) {
            Log.w(TAG, "restart after " + action + " failed: " + t.getMessage());
        }
    }
}
