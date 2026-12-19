// Clipboard: runs on the phone as the adb shell user (via app_process) to read and write the
// phone's clipboard. Same FakeContext trick scrcpy uses so the system clipboard service accepts
// calls from the shell package.
//
// Usage (from the Mac):
//   adb push clipboard.dex /data/local/tmp/
//   adb shell CLASSPATH=/data/local/tmp/clipboard.dex app_process / Clipboard get
//   adb shell CLASSPATH=/data/local/tmp/clipboard.dex app_process / Clipboard set <base64>
//   adb shell CLASSPATH=/data/local/tmp/clipboard.dex app_process / Clipboard watch
//
// watch mode keeps running: it prints "CLIP <base64>" whenever the phone clipboard changes
// (and once at start if non-empty), and reads commands on stdin:
//   SET <base64>   set the phone clipboard
//   GET            print the current clipboard now
//   PING           print "PONG"
// Text is base64-encoded so newlines, quotes and non-ASCII survive the adb shell pipe.

import android.app.Application;
import android.content.AttributionSource;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.pm.ApplicationInfo;
import android.os.Process;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

public final class Clipboard {
    static final String PKG = "com.android.shell";
    static final int MAX_BYTES = 512 * 1024;

    static final class FakeContext extends ContextWrapper {
        FakeContext(Context base) { super(base); }
        @Override public String getPackageName() { return PKG; }
        @Override public String getOpPackageName() { return PKG; }
        @Override public AttributionSource getAttributionSource() {
            return new AttributionSource.Builder(Process.SHELL_UID).setPackageName(PKG).build();
        }
        @Override public Context getApplicationContext() { return this; }

        // The system context creates ClipboardManager bound to package "android", which the
        // clipboard service rejects for uid 2000. scrcpy's fix: rebind mContext to this.
        @Override public Object getSystemService(String name) {
            Object service = super.getSystemService(name);
            if (service != null && (Context.CLIPBOARD_SERVICE.equals(name) || "semclipboard".equals(name)
                    || Context.ACTIVITY_SERVICE.equals(name) || "tethering".equals(name))) {
                try {
                    Field f = service.getClass().getDeclaredField("mContext");
                    f.setAccessible(true);
                    f.set(service, this);
                } catch (ReflectiveOperationException e) {
                    throw new RuntimeException(e);
                }
            }
            return service;
        }
    }

    static void set(Class<?> cls, Object obj, String field, Object value) throws Exception {
        Field f = cls.getDeclaredField(field);
        f.setAccessible(true);
        f.set(obj, value);
    }

    static Context setupContext() throws Exception {
        Class<?> atClass = Class.forName("android.app.ActivityThread");
        Constructor<?> c = atClass.getDeclaredConstructor();
        c.setAccessible(true);
        Object activityThread = c.newInstance();
        set(atClass, null, "sCurrentActivityThread", activityThread);
        Field sys = atClass.getDeclaredField("mSystemThread");
        sys.setAccessible(true);
        sys.setBoolean(activityThread, true);

        Class<?> abd = Class.forName("android.app.ActivityThread$AppBindData");
        Constructor<?> abdc = abd.getDeclaredConstructor();
        abdc.setAccessible(true);
        Object bindData = abdc.newInstance();
        ApplicationInfo ai = new ApplicationInfo();
        ai.packageName = PKG;
        set(abd, bindData, "appInfo", ai);
        set(atClass, activityThread, "mBoundApplication", bindData);

        // Samsung's CompatSandbox reads ActivityThread.getConfiguration() while creating the system
        // context, which NPEs unless mConfigurationController is set.
        try {
            Class<?> ccClass = Class.forName("android.app.ConfigurationController");
            Class<?> atiClass = Class.forName("android.app.ActivityThreadInternal");
            Constructor<?> ccc = ccClass.getDeclaredConstructor(atiClass);
            ccc.setAccessible(true);
            set(atClass, activityThread, "mConfigurationController", ccc.newInstance(activityThread));
        } catch (Throwable ignored) {
        }

        Method gsc = atClass.getDeclaredMethod("getSystemContext");
        gsc.setAccessible(true);
        FakeContext fakeContext = new FakeContext((Context) gsc.invoke(activityThread));

        Application app = new Application();
        set(ContextWrapper.class, app, "mBase", fakeContext);
        set(atClass, activityThread, "mInitialApplication", app);

        try {
            Method init = atClass.getDeclaredMethod("initializeMainlineModules");
            init.setAccessible(true);
            init.invoke(null);
        } catch (Throwable ignored) {
        }
        return fakeContext;
    }

    static ClipboardManager manager;

    static String readText() {
        try {
            ClipData clip = manager.getPrimaryClip();
            if (clip == null || clip.getItemCount() == 0) return null;
            ClipData.Item item = clip.getItemAt(0);
            CharSequence cs = item.getText();
            if (cs == null) {
                CharSequence co = item.coerceToText(null);
                cs = co;
            }
            if (cs == null) return null;
            String s = cs.toString();
            if (s.getBytes(StandardCharsets.UTF_8).length > MAX_BYTES) return null;
            return s;
        } catch (Throwable t) {
            return null;
        }
    }

    static String b64(String s) {
        return Base64.getEncoder().encodeToString(s.getBytes(StandardCharsets.UTF_8));
    }

    static String unb64(String s) {
        return new String(Base64.getDecoder().decode(s), StandardCharsets.UTF_8);
    }

    static void printClip(PrintStream out, String text) {
        if (text == null) {
            out.println("CLIP -");
        } else {
            out.println("CLIP " + b64(text));
        }
        out.flush();
    }

    public static void main(String[] args) {
        PrintStream out = System.out;
        try {
            android.os.Looper.prepareMainLooper();
            Context ctx = setupContext();
            manager = (ClipboardManager) ctx.getSystemService(Context.CLIPBOARD_SERVICE);
            if (manager == null) {
                out.println("ERR no clipboard service");
                return;
            }
            String mode = args.length > 0 ? args[0] : "get";
            if (mode.equals("get")) {
                printClip(out, readText());
                return;
            }
            if (mode.equals("set")) {
                if (args.length < 2) { out.println("ERR missing text"); return; }
                String text = unb64(args[1]);
                manager.setPrimaryClip(ClipData.newPlainText("droid-bridge", text));
                out.println("OK");
                return;
            }
            if (!mode.equals("watch")) {
                out.println("ERR unknown mode " + mode);
                return;
            }
            // watch: stdin reader thread sets the clipboard, main thread polls for changes
            final String[] last = {null};
            Thread reader = new Thread(() -> {
                try {
                    BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
                    String line;
                    while ((line = in.readLine()) != null) {
                        line = line.trim();
                        if (line.isEmpty()) continue;
                        if (line.equals("PING")) {
                            out.println("PONG");
                            out.flush();
                        } else if (line.equals("GET")) {
                            synchronized (last) {
                                String t = readText();
                                last[0] = t;
                                printClip(out, t);
                            }
                        } else if (line.startsWith("SET ")) {
                            String text = unb64(line.substring(4));
                            synchronized (last) {
                                last[0] = text; // don't echo our own write back as a phone change
                                try {
                                    manager.setPrimaryClip(ClipData.newPlainText("droid-bridge", text));
                                    out.println("OK");
                                } catch (Throwable t) {
                                    out.println("ERR " + t);
                                }
                                out.flush();
                            }
                        }
                    }
                } catch (Throwable t) {
                    out.println("ERR stdin " + t);
                }
                System.exit(0); // adb pipe closed -> parent gone
            }, "clip-stdin");
            reader.setDaemon(true);
            reader.start();

            out.println("READY");
            out.flush();
            while (true) {
                Thread.sleep(250);
                String t;
                synchronized (last) {
                    t = readText();
                    if (t == null) continue;
                    if (t.equals(last[0])) continue;
                    last[0] = t;
                }
                printClip(out, t);
            }
        } catch (Throwable t) {
            out.println("ERR " + describe(t));
            out.flush();
        }
    }

    static String describe(Throwable t) {
        StringBuilder sb = new StringBuilder();
        while (t != null) {
            if (sb.length() > 0) sb.append(" <- ");
            sb.append(t);
            if (t.getStackTrace().length > 0) sb.append(" at ").append(t.getStackTrace()[0]);
            t = t.getCause();
        }
        return sb.toString();
    }
}
