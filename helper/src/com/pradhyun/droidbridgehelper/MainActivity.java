package com.pradhyun.droidbridgehelper;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.Switch;
import android.widget.TextView;

public class MainActivity extends Activity {
    private TextView status;
    private final Handler handler = new Handler(Looper.getMainLooper());

    private final Runnable refresh = new Runnable() {
        @Override public void run() {
            updateStatus();
            handler.postDelayed(this, 1000);
        }
    };

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("Droid Bridge Helper");
        title.setTextSize(24);
        title.setPadding(0, 0, 0, pad / 2);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Keeps wireless debugging switched on so your Mac can always reconnect. "
                + "Android turns it off on every Wi-Fi drop; this app turns it back on.");
        sub.setTextSize(14);
        sub.setPadding(0, 0, 0, pad);
        root.addView(sub);

        Switch sw = new Switch(this);
        sw.setText("Keep wireless debugging on");
        sw.setTextSize(18);
        sw.setChecked(KeeperService.isEnabled(this));
        sw.setOnCheckedChangeListener((b, on) -> {
            KeeperService.setEnabled(this, on);
            Intent i = new Intent(this, KeeperService.class);
            if (on) startForegroundService(i);
            updateStatus();
        });
        root.addView(sw);

        status = new TextView(this);
        status.setTextSize(15);
        status.setPadding(0, pad, 0, pad);
        status.setTextIsSelectable(true);
        root.addView(status);

        Button battery = new Button(this);
        battery.setText("Allow background use (battery)");
        battery.setOnClickListener(v -> {
            try {
                Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:" + getPackageName()));
                startActivity(i);
            } catch (Throwable t) {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            }
        });
        root.addView(battery);

        Button dev = new Button(this);
        dev.setText("Open Developer options (trust this Wi-Fi)");
        dev.setOnClickListener(v -> {
            try {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS));
            } catch (Throwable ignored) {
            }
        });
        root.addView(dev);

        if (Build.VERSION.SDK_INT >= 33) {
            try { requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1); } catch (Throwable ignored) {}
        }

        if (KeeperService.isEnabled(this)) {
            try { startForegroundService(new Intent(this, KeeperService.class)); } catch (Throwable ignored) {}
        }

        setContentView(root);
        handler.post(refresh);
    }

    private void updateStatus() {
        boolean granted = checkCallingOrSelfPermission(Manifest.permission.WRITE_SECURE_SETTINGS)
                == android.content.pm.PackageManager.PERMISSION_GRANTED;
        boolean wifi = StatusServer.wifiConnected(this);
        int adbWifi = StatusServer.adbWifiEnabled(this);
        int port = StatusServer.adbPort();
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        boolean ignoringBattery = pm != null && pm.isIgnoringBatteryOptimizations(getPackageName());

        StringBuilder sb = new StringBuilder();
        sb.append("Permission: ").append(granted ? "OK" : "MISSING (grant WRITE_SECURE_SETTINGS from the Mac)").append('\n');
        sb.append("Wi-Fi: ").append(wifi ? "connected" : "not connected");
        if (wifi) sb.append(" (").append(StatusServer.wifiSsid(this)).append(')');
        sb.append('\n');
        sb.append("Wireless debugging: ").append(adbWifi == 1 ? "ON" : "off");
        if (port > 0) sb.append(" (adb port ").append(port).append(')');
        sb.append('\n');
        sb.append("Background: ").append(ignoringBattery ? "unrestricted" : "may be limited by battery saver").append('\n');
        sb.append("Mac helper endpoint: port ").append(StatusServer.PORT);
        status.setText(sb.toString());
        status.setTextColor(granted ? Color.rgb(0, 120, 0) : Color.rgb(180, 0, 0));
    }

    @Override protected void onResume() {
        super.onResume();
        handler.post(refresh);
    }

    @Override protected void onPause() {
        super.onPause();
        handler.removeCallbacks(refresh);
    }
}
