package com.pradhyun.droidbridgehelper;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.provider.Settings;

/**
 * Keeps Android's wireless debugging switched on.
 *
 * Android's AdbDebuggingManager sets Settings.Global.ADB_WIFI_ENABLED to 0 on every Wi-Fi
 * disconnect (and at boot before Wi-Fi is up), which is why wireless debugging "turns itself off".
 * AdbService watches that setting: writing 1 starts wireless debugging again (on a Wi-Fi network
 * the user has already trusted once). This service does that automatically.
 */
public class KeeperService extends Service {
    static final String PREFS = "keeper";
    static final String KEY_ENABLED = "enabled";
    static final String CHANNEL = "keeper";
    static final int NOTIF_ID = 1;
    static final long TICK_MS = 3000;
    static final long RETRY_AFTER_REFUSAL_MS = 120_000;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private boolean pendingVerify = false;
    private long wroteAt = 0;
    private long backoffUntil = 0;
    private boolean warnedUntrusted = false;
    private String lastNotifText = "";

    static boolean isTcpipMode(Context c) {
        return c.getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean("tcpip_mode", false);
    }

    static void setTcpipMode(Context c, boolean on) {
        SharedPreferences p = c.getSharedPreferences(PREFS, MODE_PRIVATE);
        p.edit().putBoolean("tcpip_mode", on).apply();
    }

    static boolean isEnabled(Context c) {
        return c.getSharedPreferences(PREFS, MODE_PRIVATE).getBoolean(KEY_ENABLED, true);
    }

    static void setEnabled(Context c, boolean on) {
        SharedPreferences p = c.getSharedPreferences(PREFS, MODE_PRIVATE);
        p.edit().putBoolean(KEY_ENABLED, on).apply();
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            try { step(); } catch (Throwable ignored) {}
            handler.postDelayed(this, TICK_MS);
        }
    };

    private void step() {
        boolean enabled = isEnabled(this);
        boolean wifi = StatusServer.wifiConnected(this);
        int adbWifi = StatusServer.adbWifiEnabled(this);
        long now = System.currentTimeMillis();

        if (!enabled) {
            pendingVerify = false;
            setNotif("Paused — wireless debugging is managed by you");
            return;
        }
        if (isTcpipMode(this)) {
            pendingVerify = false;
            setNotif("Bluetooth / adb tcpip mode — wireless debugging left off");
            return;
        }
        if (!wifi) {
            setNotif("Waiting for Wi-Fi…");
            return;
        }
        // We wrote 1 a moment ago: did the system keep it, or refuse (untrusted network / no permission)?
        if (pendingVerify && now - wroteAt >= 4000) {
            pendingVerify = false;
            if (StatusServer.adbWifiEnabled(this) == 0) {
                backoffUntil = now + RETRY_AFTER_REFUSAL_MS;
                if (!warnedUntrusted) {
                    warnedUntrusted = true;
                    setNotif("Couldn't enable: allow this Wi-Fi once in Developer options → Wireless debugging");
                }
            }
        }
        if (adbWifi == 1) {
            backoffUntil = 0;
            warnedUntrusted = false;
            pendingVerify = false;
            int port = StatusServer.adbPort();
            setNotif(port > 0 ? "Wireless debugging kept on (port " + port + ")" : "Wireless debugging kept on");
            return;
        }
        // adb_wifi_enabled == 0 while on Wi-Fi: turn it back on
        if (now >= backoffUntil && !pendingVerify) {
            try {
                Settings.Global.putInt(getContentResolver(), "adb_wifi_enabled", 1);
                pendingVerify = true;
                wroteAt = now;
                setNotif("Re-enabling wireless debugging…");
            } catch (SecurityException e) {
                backoffUntil = now + RETRY_AFTER_REFUSAL_MS;
                if (!warnedUntrusted) {
                    warnedUntrusted = true;
                    setNotif("Missing permission — run: adb shell pm grant com.pradhyun.droidbridgehelper android.permission.WRITE_SECURE_SETTINGS");
                }
            }
        }
    }

    private void setNotif(String text) {
        if (text.equals(lastNotifText)) return;
        lastNotifText = text;
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        Intent i = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 0, i, PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(this, CHANNEL)
                .setContentTitle("Droid Bridge Helper")
                .setContentText(text)
                .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
                .setContentIntent(pi)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .build();
        nm.notify(NOTIF_ID, n);
    }

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        NotificationChannel ch = new NotificationChannel(CHANNEL, "Droid Bridge Helper", NotificationManager.IMPORTANCE_LOW);
        ch.setShowBadge(false);
        nm.createNotificationChannel(ch);
        setNotif("Starting…");
        startForeground(NOTIF_ID, new Notification.Builder(this, CHANNEL)
                .setContentTitle("Droid Bridge Helper")
                .setContentText("Starting…")
                .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
                .setOngoing(true).build());
        StatusServer.start(this);
        BtBridge.start(this);
        handler.post(tick);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override public void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        StatusServer.stop();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
