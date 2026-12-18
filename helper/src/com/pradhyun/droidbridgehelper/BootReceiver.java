package com.pradhyun.droidbridgehelper;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        try {
            Intent i = new Intent(context, KeeperService.class);
            context.startForegroundService(i);
        } catch (Throwable ignored) {
        }
    }
}
