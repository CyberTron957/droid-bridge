// Tether: runs on the phone as the adb shell user (via app_process) to control the Wi-Fi hotspot.
//
// Usage:
//   adb shell CLASSPATH=/data/local/tmp/droidclipboard.dex app_process / Tether config
//   adb shell CLASSPATH=/data/local/tmp/droidclipboard.dex app_process / Tether start
//   adb shell CLASSPATH=/data/local/tmp/droidclipboard.dex app_process / Tether stop
//   adb shell CLASSPATH=/data/local/tmp/droidclipboard.dex app_process / Tether status
//
// Output lines: SSID=<ssid>, PASS=<passphrase>, IP=<hotspot address>, STARTED / FAILED <code>, STOPPED

import android.content.Context;
import android.net.wifi.WifiManager;
import android.os.Looper;

import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.net.NetworkInterface;
import java.util.Collections;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

public final class Tether {
    static void log(String s) { System.out.println(s); System.out.flush(); }

    public static void main(String[] args) {
        try {
            run(args);
        } catch (Throwable t) {
            log("ERR " + Clipboard.describe(t));
        }
        System.exit(0);
    }

    static void run(String[] args) {
        try {
            Looper.prepareMainLooper();
            Context ctx = Clipboard.setupContext();
            String mode = args.length > 0 ? args[0] : "status";
            if (mode.equals("config")) {
                printConfig(ctx);
                return;
            }
            if (mode.equals("status")) {
                printConfig(ctx);
                printIp();
                return;
            }
            Object tm = ctx.getSystemService("tethering");
            if (tm == null) { log("FAILED no tethering service"); return; }
            Class<?> tmClass = Class.forName("android.net.TetheringManager");
            int wifiType = tmClass.getField("TETHERING_WIFI").getInt(null);
            if (mode.equals("start")) {
                Class<?> cbClass = Class.forName("android.net.TetheringManager$StartTetheringCallback");
                final CountDownLatch latch = new CountDownLatch(1);
                final AtomicInteger result = new AtomicInteger(-999);
                Object cb = Proxy.newProxyInstance(cbClass.getClassLoader(), new Class<?>[]{cbClass}, new InvocationHandler() {
                    @Override public Object invoke(Object proxy, Method method, Object[] a) {
                        if (method.getName().equals("onTetheringStarted")) { result.set(0); latch.countDown(); }
                        else if (method.getName().equals("onTetheringFailed")) { result.set(a != null && a.length > 0 ? (Integer) a[0] : -1); latch.countDown(); }
                        return null;
                    }
                });
                Method start = tmClass.getMethod("startTethering", int.class, Executor.class, cbClass);
                start.invoke(tm, wifiType, (Executor) Runnable::run, cb);
                boolean ok = latch.await(15, TimeUnit.SECONDS);
                if (!ok) { log("FAILED timeout"); return; }
                if (result.get() != 0) { log("FAILED " + result.get()); return; }
                Thread.sleep(1500);
                log("STARTED");
                printConfig(ctx);
                printIp();
                return;
            }
            if (mode.equals("stop")) {
                Method stop = tmClass.getMethod("stopTethering", int.class);
                stop.invoke(tm, wifiType);
                log("STOPPED");
                return;
            }
            log("ERR unknown mode " + mode);
        } catch (Throwable t) {
            log("ERR " + Clipboard.describe(t));
        }
    }

    static void printConfig(Context ctx) {
        try {
            WifiManager wm = (WifiManager) ctx.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            Object conf = wm.getClass().getMethod("getSoftApConfiguration").invoke(wm);
            if (conf != null) {
                Object ssid = conf.getClass().getMethod("getSsid").invoke(conf);
                Object pass = conf.getClass().getMethod("getPassphrase").invoke(conf);
                if (ssid != null) log("SSID=" + ssid);
                if (pass != null) log("PASS=" + pass);
                return;
            }
        } catch (Throwable t) {
            log("ERR config " + Clipboard.describe(t));
        }
    }

    static void printIp() {
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                String name = ni.getName();
                if (ni.isLoopback()) continue;
                if (!(name.startsWith("ap") || name.startsWith("softap") || name.contains("swlan"))) continue;
                for (java.net.InetAddress a : Collections.list(ni.getInetAddresses())) {
                    if (a instanceof java.net.Inet4Address) log("IP=" + a.getHostAddress() + " IFACE=" + name);
                }
            }
        } catch (Throwable t) {
            log("ERR ip " + t);
        }
    }
}
