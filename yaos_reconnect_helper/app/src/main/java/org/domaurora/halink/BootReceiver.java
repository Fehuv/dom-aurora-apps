package org.domaurora.halink;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public final class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        if (Intent.ACTION_MY_PACKAGE_REPLACED.equals(intent.getAction())) {
            // Previous experimental GATT mode must not run after upgrade.
            Prefs.get(context).edit().putBoolean("enabled", false).apply();
            return;
        }
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        if (!Prefs.menuEnabled(context) || !Prefs.granted(context)) return;
        if (!Prefs.menuAccess(context)) {
            Prefs.status(context, "Спецвозможность Home Assistant Link выключена.");
            return;
        }
        Prefs.status(context, "Автоподключение при запуске ТВ запрошено.");
        Prefs.requestMenu(context, true);
    }
}
