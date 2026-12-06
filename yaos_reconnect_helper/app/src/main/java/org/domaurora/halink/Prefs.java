package org.domaurora.halink;

import android.Manifest;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;

final class Prefs {
    static SharedPreferences get(Context c) {
        return c.getSharedPreferences("link", Context.MODE_PRIVATE);
    }
    static boolean granted(Context c) {
        return c.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
            == PackageManager.PERMISSION_GRANTED;
    }
    static boolean enabled(Context c) {
        return get(c).getBoolean("enabled", false);
    }
    static boolean menuEnabled(Context c) {
        return get(c).getBoolean("menu_enabled", false);
    }
    static boolean menuAccess(Context c) {
        android.view.accessibility.AccessibilityManager manager =
            c.getSystemService(android.view.accessibility.AccessibilityManager.class);
        if (manager == null) return false;
        for (android.accessibilityservice.AccessibilityServiceInfo info :
                manager.getEnabledAccessibilityServiceList(android.accessibilityservice.AccessibilityServiceInfo.FEEDBACK_ALL_MASK)) {
            android.content.pm.ServiceInfo service = info.getResolveInfo().serviceInfo;
            if (service != null && c.getPackageName().equals(service.packageName)
                    && MenuReconnectService.class.getName().equals(service.name)) return true;
        }
        return false;
    }
    static void requestMenu(Context c, boolean boot) {
        get(c).edit().putBoolean("menu_boot", boot)
            .putLong("menu_request", System.currentTimeMillis()).apply();
    }
    static String peer(Context c) {
        return get(c).getString("peer", "");
    }
    static void status(Context c, String text) {
        get(c).edit().putString("status", text)
            .putLong("updated", System.currentTimeMillis()).apply();
    }
}
