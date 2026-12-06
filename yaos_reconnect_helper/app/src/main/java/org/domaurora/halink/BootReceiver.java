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
        // BOOT_COMPLETED can arrive before AccessibilityService is bound.
        // Queue only an earlier user opt-in; actual execution still requires
        // Android to bind the authorized service. Never grant permissions.
        if (Boolean.FALSE.equals(Prefs.menuConfigured(context)) && !Prefs.menuAccess(context)) {
            Prefs.status(context, "Спецвозможность Home Assistant Link выключена.");
            return;
        }
        Prefs.status(context, "Автоподключение запрошено. Ожидание запуска службы Android.");
        Prefs.requestMenu(context, true);
    }
}
