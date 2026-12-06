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
    static String peer(Context c) {
        return get(c).getString("peer", "");
    }
    static void status(Context c, String text) {
        get(c).edit().putString("status", text)
            .putLong("updated", System.currentTimeMillis()).apply();
    }
}
