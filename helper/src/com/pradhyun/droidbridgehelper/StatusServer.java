package com.pradhyun.droidbridgehelper;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.BatteryManager;
import android.os.BatteryManager;
import android.provider.Settings;

import java.io.BufferedReader;
import java.io.FileReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

/** Tiny HTTP status endpoint + mDNS advertisement so the Mac can find the current adb port. */
public final class StatusServer {
    public static final int PORT = 27185;
    static final String SERVICE_TYPE = "_droidbridge._tcp";

    private static volatile boolean running = false;
    private static volatile int nsdAdbPort = 0; // adbd's port learned via its mDNS advertisement
    private static ServerSocket server;
    private static NsdManager.RegistrationListener nsdListener;
    private static NsdManager.DiscoveryListener adbDiscovery;

    private StatusServer() {}

    public static int adbWifiEnabled(Context c) {
        return Settings.Global.getInt(c.getContentResolver(), "adb_wifi_enabled", 0);
    }

    public static boolean wifiConnected(Context c) {
        ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (cm == null) return false;
        Network n = cm.getActiveNetwork();
        if (n == null) return false;
        NetworkCapabilities caps = cm.getNetworkCapabilities(n);
        return caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI);
    }

    public static String wifiSsid(Context c) {
        try {
            WifiManager wm = (WifiManager) c.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            WifiInfo info = wm == null ? null : wm.getConnectionInfo();
            String ssid = info == null ? null : info.getSSID();
            if (ssid == null || ssid.equals("<unknown ssid>")) return "";
            if (ssid.length() > 1 && ssid.startsWith("\"") && ssid.endsWith("\"")) ssid = ssid.substring(1, ssid.length() - 1);
            return ssid;
        } catch (Throwable t) {
            return "";
        }
    }

    public static int batteryLevel(Context c) {
        try {
            BatteryManager bm = (BatteryManager) c.getSystemService(Context.BATTERY_SERVICE);
            return bm == null ? -1 : bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY);
        } catch (Throwable t) {
            return -1;
        }
    }

    /**
     * The port adbd is listening on, read from /proc/net/tcp{,6} (sockets owned by uid 2000 = shell).
     * Returns 0 when unavailable.
     */
    public static int adbPort() {
        if (nsdAdbPort > 0) return nsdAdbPort;
        for (String path : new String[]{"/proc/net/tcp6", "/proc/net/tcp"}) {
            try (BufferedReader r = new BufferedReader(new FileReader(path))) {
                String line;
                boolean first = true;
                while ((line = r.readLine()) != null) {
                    if (first) { first = false; continue; }
                    String[] f = line.trim().split("\\s+");
                    if (f.length < 8) continue;
                    String state = f[3];
                    int uid = parseIntSafe(f[7]);
                    if (!"0A".equalsIgnoreCase(state) || uid != 2000) continue; // 0A = LISTEN, 2000 = shell/adbd
                    String local = f[1];
                    int idx = local.lastIndexOf(':');
                    if (idx < 0) continue;
                    int port = Integer.parseInt(local.substring(idx + 1), 16);
                    if (port > 0 && port != 5037) return port;
                }
            } catch (Throwable ignored) {
            }
        }
        return 0;
    }

    private static int parseIntSafe(String s) {
        try { return Integer.parseInt(s); } catch (Exception e) { return -1; }
    }

    public static String statusJson(Context c) {
        int port = adbPort();
        String ssid = wifiSsid(c).replace("\\", "\\\\").replace("\"", "\\\"");
        return String.format(Locale.US,
                "{\"adb_port\":%d,\"adb_wifi_enabled\":%d,\"wifi_connected\":%b,\"wifi_ssid\":\"%s\","
                        + "\"battery\":%d,\"enabled\":%b,\"service\":%b,\"tcpip_mode\":%b}",
                port, adbWifiEnabled(c), wifiConnected(c), ssid, batteryLevel(c),
                KeeperService.isEnabled(c), running, KeeperService.isTcpipMode(c));
    }

    public static synchronized void start(final Context ctx) {
        if (running) return;
        running = true;
        final Context app = ctx.getApplicationContext();
        Thread t = new Thread(() -> {
            try {
                server = new ServerSocket();
                server.setReuseAddress(true);
                server.bind(new InetSocketAddress(PORT));
                while (running) {
                    try (Socket s = server.accept()) {
                        s.setSoTimeout(2000);
                        BufferedReader in = new BufferedReader(new InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8));
                        String req = in.readLine();
                        if (req != null && req.startsWith("GET /mode")) {
                            boolean tcpip = req.contains("tcpip=1");
                            KeeperService.setTcpipMode(app, tcpip);
                            if (tcpip) {
                                try { Settings.Global.putInt(app.getContentResolver(), "adb_wifi_enabled", 0); } catch (Throwable ignored) {}
                            }
                        }
                        String body = statusJson(app);
                        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
                        OutputStream out = s.getOutputStream();
                        out.write(("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                + bytes.length + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.UTF_8));
                        out.write(bytes);
                        out.flush();
                    } catch (Throwable ignored) {
                    }
                }
            } catch (Throwable e) {
                running = false;
            }
        }, "status-server");
        t.setDaemon(true);
        t.start();
        registerNsd(app);
        discoverAdbPort(app);
    }

    /**
     * Apps cannot read /proc/net/tcp on Android 10+, so learn adbd's current wireless debugging
     * port from the mDNS service adbd advertises on this phone (_adb-tls-connect._tcp).
     */
    private static void discoverAdbPort(final Context app) {
        try {
            final NsdManager nsd = (NsdManager) app.getSystemService(Context.NSD_SERVICE);
            if (nsd == null) return;
            if (adbDiscovery != null) {
                try { nsd.stopServiceDiscovery(adbDiscovery); } catch (Throwable ignored) {}
            }
            adbDiscovery = new NsdManager.DiscoveryListener() {
                public void onDiscoveryStarted(String type) {}
                public void onServiceFound(NsdServiceInfo info) {
                    try {
                        nsd.resolveService(info, new NsdManager.ResolveListener() {
                            public void onResolveFailed(NsdServiceInfo i, int code) {}
                            public void onServiceResolved(NsdServiceInfo i) {
                                if (i.getPort() > 0) nsdAdbPort = i.getPort();
                            }
                        });
                    } catch (Throwable ignored) {
                    }
                }
                public void onServiceLost(NsdServiceInfo info) {
                    nsdAdbPort = 0;
                }
                public void onDiscoveryStopped(String type) {}
                public void onStartDiscoveryFailed(String type, int code) {}
                public void onStopDiscoveryFailed(String type, int code) {}
            };
            nsd.discoverServices("_adb-tls-connect._tcp", NsdManager.PROTOCOL_DNS_SD, adbDiscovery);
        } catch (Throwable ignored) {
        }
    }

    private static void registerNsd(Context app) {
        try {
            NsdManager nsd = (NsdManager) app.getSystemService(Context.NSD_SERVICE);
            if (nsd == null) return;
            NsdServiceInfo info = new NsdServiceInfo();
            info.setServiceName("droid-bridge");
            info.setServiceType(SERVICE_TYPE);
            info.setPort(PORT);
            nsdListener = new NsdManager.RegistrationListener() {
                public void onServiceRegistered(NsdServiceInfo i) {}
                public void onRegistrationFailed(NsdServiceInfo i, int code) {}
                public void onServiceUnregistered(NsdServiceInfo i) {}
                public void onUnregistrationFailed(NsdServiceInfo i, int code) {}
            };
            nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, nsdListener);
        } catch (Throwable ignored) {
        }
    }

    public static synchronized void stop() {
        running = false;
        try { if (server != null) server.close(); } catch (Throwable ignored) {}
        server = null;
    }
}
