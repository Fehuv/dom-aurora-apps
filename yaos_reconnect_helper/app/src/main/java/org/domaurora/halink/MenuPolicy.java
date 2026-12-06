package org.domaurora.halink;

import java.util.Collection;
import java.util.Locale;
import java.util.Set;
import java.util.HashSet;

final class MenuPolicy {
    enum Screen { UNKNOWN, LIST, DEVICE, CONNECTED }
    static String normalize(CharSequence value) {
        return value == null ? "" : value.toString().trim().replaceAll("\\s+", " ").toLowerCase(Locale.ROOT);
    }
    static boolean peerName(CharSequence value) {
        return normalize(value).replace(" ", "").equals("homeassistant");
    }
    static Screen screen(Collection<String> labels) {
        Set<String> s = new HashSet<>();
        for (String value : labels) s.add(normalize(value));
        if (s.contains("home assistant") && s.contains("переименовать") && s.contains("удалить")
                && !s.contains("пульты и аксессуары") && !s.contains("добавить устройство")) {
            if (s.contains("отключить") && !s.contains("подключить")) return Screen.CONNECTED;
            if (s.contains("подключить") && !s.contains("отключить")) return Screen.DEVICE;
        }
        if (s.contains("пульты и аксессуары") && s.contains("добавить устройство")
                && s.contains("home assistant") && !s.contains("удалить")) return Screen.LIST;
        return Screen.UNKNOWN;
    }
    static boolean safeRow(Collection<String> labels, String target) {
        boolean found = false;
        String t = normalize(target);
        for (String value : labels) {
            String s = normalize(value);
            if (s.isEmpty()) continue;
            if (s.equals(t)) found = true;
            else if (!t.equals("home assistant") || !(s.equals("подключено") || s.equals("не подключено"))) return false;
        }
        return found;
    }
}
