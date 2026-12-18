package com.pradhyun.droidbridgehelper;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothServerSocket;
import android.bluetooth.BluetoothSocket;
import android.content.Context;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.util.UUID;

/**
 * Bluetooth bridge: listens on an RFCOMM service ("Droid Bridge") and forwards each connection to
 * adbd on 127.0.0.1:5555 (which is listening after `adb tcpip 5555`). The Mac opens the RFCOMM
 * channel and exposes it as a local TCP port, so adb works over Bluetooth with no Wi-Fi at all.
 */
public final class BtBridge {
    public static final UUID UUID_BRIDGE = UUID.fromString("6d726f69-642d-6272-6964-676500000001");
    public static final String SERVICE_NAME = "Droid Bridge";
    public static final int ADBD_PORT = 5555;

    private static volatile boolean started = false;
    private static volatile boolean connected = false;

    private BtBridge() {}

    public static boolean isConnected() {
        return connected;
    }

    public static synchronized void start(final Context ctx) {
        if (started) return;
        started = true;
        Thread t = new Thread(() -> {
            while (true) {
                BluetoothServerSocket server = null;
                try {
                    BluetoothAdapter adapter = BluetoothAdapter.getDefaultAdapter();
                    if (adapter == null || !adapter.isEnabled()) {
                        Thread.sleep(3000);
                        continue;
                    }
                    server = adapter.listenUsingInsecureRfcommWithServiceRecord(SERVICE_NAME, UUID_BRIDGE);
                    android.util.Log.i("BtBridge", "listening: " + server);
                    while (true) {
                        BluetoothSocket bt = server.accept(); // blocks until the Mac connects
                        connected = true;
                        android.util.Log.i("BtBridge", "accepted connection");
                        try {
                            handle(bt);
                        } catch (Throwable e) {
                            android.util.Log.w("BtBridge", "handle failed: " + e);
                        } finally {
                            android.util.Log.i("BtBridge", "connection ended");
                            connected = false;
                            try { bt.close(); } catch (Throwable ignored) {}
                        }
                    }
                } catch (Throwable e) {
                    try { if (server != null) server.close(); } catch (Throwable ignored) {}
                    try { Thread.sleep(2000); } catch (InterruptedException ignored) {}
                }
            }
        }, "bt-bridge");
        t.setDaemon(true);
        t.start();
    }

    private static void handle(BluetoothSocket bt) throws Exception {
        final InputStream btIn = bt.getInputStream();
        final OutputStream btOut = bt.getOutputStream();
        // The Mac probes with "PING\n" so it can tell our channel from other RFCOMM services.
        byte[] probe = new byte[5];
        int got = 0;
        while (got < 5) {
            int n = btIn.read(probe, got, 5 - got);
            if (n < 0) throw new IOException("eof");
            got += n;
        }
        if (!new String(probe, StandardCharsets.US_ASCII).equals("PING\n")) throw new IOException("not droid bridge");
        btOut.write("PONG\n".getBytes(StandardCharsets.US_ASCII));
        btOut.flush();
        android.util.Log.i("BtBridge", "PING ok, connecting adbd");
        Socket local = new Socket();
        local.connect(new InetSocketAddress("127.0.0.1", ADBD_PORT), 3000);
        android.util.Log.i("BtBridge", "adbd connected");
        final InputStream tcpIn = local.getInputStream();
        final OutputStream tcpOut = local.getOutputStream();
        Thread up = new Thread(() -> pump(btIn, tcpOut, bt, local), "bt-up");
        up.setDaemon(true);
        up.start();
        pump(tcpIn, btOut, bt, local); // down: adbd -> Mac (runs on this thread)
    }

    private static void pump(InputStream in, OutputStream out, BluetoothSocket bt, Socket local) {
        byte[] buf = new byte[4096];
        try {
            int n;
            while ((n = in.read(buf)) > 0) {
                android.util.Log.i("BtBridge", "pump " + Thread.currentThread().getName() + " " + n);
                out.write(buf, 0, n);
                out.flush();
            }
        } catch (Throwable e) {
            android.util.Log.w("BtBridge", "pump ended: " + e);
        } finally {
            try { bt.close(); } catch (Throwable ignored) {}
            try { local.close(); } catch (Throwable ignored) {}
        }
    }
}
