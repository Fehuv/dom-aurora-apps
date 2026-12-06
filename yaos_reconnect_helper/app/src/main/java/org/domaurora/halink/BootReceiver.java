package org.domaurora.halink;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public final class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) return;
        if (!Prefs.enabled(context) || !Prefs.granted(context)) return;
        try {
            context.startForegroundService(new Intent(context, ReconnectService.class));
        } catch (RuntimeException e) {
            Prefs.status(context, "YaOS не разрешила фоновый запуск. Откройте Home Assistant Link.");
        }
    }
}
