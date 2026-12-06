package org.domaurora.halink;

import android.Manifest;
import android.content.Context;
import android.content.ComponentName;
import android.provider.Settings;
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
    private static ComponentName component(Context c) {
        return new ComponentName(c, MenuReconnectService.class);
    }
    private static boolean containsComponent(Context c, String list) {
        if (list == null) return false;
        for (String item : list.split(":")) {
            if (component(c).equals(ComponentName.unflattenFromString(item))) return true;
        }
        return false;
    }
    /** Read only. Null means the vendor did not expose this setting. */
    static Boolean menuConfigured(Context c) {
        try {
            String list = Settings.Secure.getString(c.getContentResolver(),
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
            return list == null ? null : containsComponent(c, list);
        } catch (RuntimeException e) {
            return null;
        }
    }
    static boolean menuListed(Context c, boolean enabledOnly) {
        try {
            android.view.accessibility.AccessibilityManager manager =
                c.getSystemService(android.view.accessibility.AccessibilityManager.class);
            if (manager == null) return false;
            java.util.List<android.accessibilityservice.AccessibilityServiceInfo> list = enabledOnly
                ? manager.getEnabledAccessibilityServiceList(android.accessibilityservice.AccessibilityServiceInfo.FEEDBACK_ALL_MASK)
                : manager.getInstalledAccessibilityServiceList();
            for (android.accessibilityservice.AccessibilityServiceInfo info : list) {
                String id = info.getId();
                if (id != null && component(c).equals(ComponentName.unflattenFromString(id))) return true;
                android.content.pm.ResolveInfo resolve = info.getResolveInfo();
                android.content.pm.ServiceInfo service = resolve == null ? null : resolve.serviceInfo;
                if (service != null && service.packageName != null && service.name != null) {
                    String name = service.name.startsWith(".")
                        ? service.packageName + service.name : service.name;
                    if (component(c).equals(new ComponentName(service.packageName, name))) return true;
                }
            }
        } catch (RuntimeException e) {
            // Diagnostics do not grant any authority when the OS denies a read.
        }
        return false;
    }
    static boolean menuAccess(Context c) {
        // Only the real lifecycle callback is authoritative. Both classes run
        // in the same process, and this value is never restored from disk.
        return MenuReconnectService.isConnected();
    }
    static String menuDiagnostics(Context c) {
        Boolean configured = menuConfigured(c);
        boolean listed = menuListed(c, true);
        return "Служба найдена: " + (menuListed(c, false) ? "да" : "не видна")
            + " · Разрешение: " + (configured == null ? "неизвестно" : configured ? "включено" : "выключено")
            + "\nСписок активных служб: " + (listed ? "да" : "нет")
            + " · Реальный запуск: " + (menuAccess(c) ? "да" : "нет");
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
