package com.pradhyun.droidbridgehelper;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        try {
            KeeperService.setTcpipMode(context, false); // adb tcpip doesn't survive reboot; go back to wireless debugging
            Intent i = new Intent(context, KeeperService.class);
            context.startForegroundService(i);
        } catch (Throwable ignored) {
        }
    }
}
