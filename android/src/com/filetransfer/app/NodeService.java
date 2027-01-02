package com.filetransfer.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

/**
 * Foreground service keeping the local LinkDrop peer node and download queue alive when app is backgrounded/locked.
 */
public class NodeService extends Service {
    private static final String TAG = "LinkDropNodeService";
    private static final String CHANNEL_ID = "linkdrop_sync_channel";
    private static final int NOTIF_ID = 4107;

    @Override
    public void onCreate() {
        super.onCreate();
        startInForeground();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        startInForeground();
        try {
            AndroidNodeRuntime.get(this).ensureStarted(null);
        } catch (Exception e) {
            Log.w(TAG, "ensureStarted failed in service: " + e.getMessage());
        }
        return START_STICKY;
    }

    private void startInForeground() {
        try {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (Build.VERSION.SDK_INT >= 26) {
                NotificationChannel ch = new NotificationChannel(CHANNEL_ID, "LinkDrop 后台同步", NotificationManager.IMPORTANCE_LOW);
                ch.setDescription("保持本机消息与文件在设备间实时同步");
                ch.setShowBadge(false);
                if (nm != null) nm.createNotificationChannel(ch);
            }

            Intent launch = new Intent(this, MainActivity.class);
            launch.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) piFlags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getActivity(this, 0, launch, piFlags);

            Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, CHANNEL_ID) : new Notification.Builder(this);
            b.setSmallIcon(android.R.drawable.stat_notify_sync)
                    .setContentTitle("LinkDrop 同步运行中")
                    .setContentText("本机消息与文件正在设备圈内实时同步")
                    .setOngoing(true)
                    .setContentIntent(pi);
            if (Build.VERSION.SDK_INT < 26) {
                b.setPriority(Notification.PRIORITY_LOW);
            }
            Notification n = b.build();
            startForeground(NOTIF_ID, n);
        } catch (Throwable t) {
            Log.w(TAG, "startForeground failed: " + t.getClass().getSimpleName() + " " + t.getMessage());
        }
    }

    @Override
    public void onDestroy() {
        // Keep shared node runtime alive for foreground UI; stop foreground notification when service torn down.
        try { stopForeground(true); } catch (Exception ignored) { }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    public static void start(Context ctx) {
        if (ctx == null) return;
        Intent it = new Intent(ctx, NodeService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(it);
            else ctx.startService(it);
        } catch (Throwable t) {
            try { ctx.startService(it); } catch (Throwable ignored) { }
        }
    }
}
