package org.domaurora.halink;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.annotation.SuppressLint;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ActivityInfo;
import android.content.pm.ApplicationInfo;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import java.util.ArrayList;
import java.util.List;

/** Explicitly opted-in, bounded automation of only the observed YaOS Bluetooth menu. */
@SuppressLint("MissingPermission")
public final class MenuReconnectService extends AccessibilityService {
    private static volatile MenuReconnectService active;
    static boolean isConnected() { return active != null; }

    private final Handler main = new Handler(Looper.getMainLooper());
    private SharedPreferences prefs;
    private boolean running;
    private boolean seenSettings;
    private long deadline;
    private long clickedAt;
    private int stage;
    private String settingsPackage;
    private final Runnable tick = this::step;
    private final Runnable start = this::startRequest;
    private final SharedPreferences.OnSharedPreferenceChangeListener listener = (p, key) -> {
        if ("menu_request".equals(key) || "menu_enabled".equals(key)) {
            main.post(this::schedule);
        }
    };

    @Override protected void onServiceConnected() {
        super.onServiceConnected();
        prefs = Prefs.get(this);
        prefs.registerOnSharedPreferenceChangeListener(listener);
        scope(null);
        active = this;
        if (!Prefs.menuEnabled(this)) {
            Prefs.status(this, "Служба подключена Android. Можно включить автоподключение.");
        }
        schedule();
    }

    private void scope(String pkg) {
        AccessibilityServiceInfo info = getServiceInfo();
        if (info == null) return;
        // Keep a valid nonzero event mask while idle, scoped to our own app.
        // No event content is read in onAccessibilityEvent. Other packages are
        // inspected only during the explicitly enabled, time-bounded run.
        info.packageNames = new String[]{pkg == null ? getPackageName() : pkg};
        info.eventTypes = pkg == null ? AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
            : AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED | AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED;
        info.notificationTimeout = 250;
        setServiceInfo(info);
    }

    private void schedule() {
        main.removeCallbacks(start);
        if (!Prefs.menuEnabled(this)) {
            if (running) finish("Автоподключение выключено");
            return;
        }
        if (running || prefs == null) return;
        long request = prefs.getLong("menu_request", 0);
        if (request <= prefs.getLong("menu_handled", 0)) return;
        long age = System.currentTimeMillis() - request;
        if (age < -5000 || age > 120000) {
            prefs.edit().putLong("menu_handled", request).apply();
            Prefs.status(this, "Запрос устарел. Откройте приложение и включите автоподключение заново.");
            return;
        }
        boolean boot = prefs.getBoolean("menu_boot", false);
        main.postDelayed(start, boot ? Math.max(1000, 15000 - age) : 500);
    }

    private boolean selectedBondIsUnique() {
        if (!Prefs.granted(this)) return false;
        BluetoothManager manager = getSystemService(BluetoothManager.class);
        BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
        if (adapter == null || !adapter.isEnabled()) return false;
        String address = Prefs.peer(this);
        int matches = 0;
        boolean selected = false;
        for (BluetoothDevice peer : adapter.getBondedDevices()) {
            if (MenuPolicy.peerName(peer.getName()) || MenuPolicy.peerName(peer.getAlias())) {
                matches++;
                selected |= address.equals(peer.getAddress())
                    && peer.getBondState() == BluetoothDevice.BOND_BONDED;
            }
        }
        return selected && matches == 1;
    }

    private void startRequest() {
        if (running || prefs == null || !Prefs.menuEnabled(this)) return;
        long request = prefs.getLong("menu_request", 0);
        if (request <= prefs.getLong("menu_handled", 0)) return;
        try {
            if (!selectedBondIsUnique()) {
                if (prefs.getBoolean("menu_boot", false) && System.currentTimeMillis() - request < 60000) {
                    main.postDelayed(start, 5000);
                    return;
                }
                prefs.edit().putLong("menu_handled", request).apply();
                finish("Нужна единственная сохранённая пара Home Assistant. Другие устройства не трогаю.");
                return;
            }
            PowerManager power = getSystemService(PowerManager.class);
            if (power != null && !power.isInteractive()) {
                if (prefs.getBoolean("menu_boot", false) && System.currentTimeMillis() - request < 60000) {
                    main.postDelayed(start, 5000);
                    return;
                }
                prefs.edit().putLong("menu_handled", request).apply();
                finish("Экран выключен. Настройки не открываю.");
                return;
            }
            prefs.edit().putLong("menu_handled", request).apply();
            Intent intent = new Intent(Settings.ACTION_BLUETOOTH_SETTINGS);
            ActivityInfo target = intent.resolveActivityInfo(getPackageManager(), 0);
            if (target == null || target.applicationInfo == null || !target.exported
                    || (target.applicationInfo.flags
                    & (ApplicationInfo.FLAG_SYSTEM | ApplicationInfo.FLAG_UPDATED_SYSTEM_APP)) == 0) {
                finish("YaOS не предоставляет штатный экран Bluetooth через Android Intent.");
                return;
            }
            settingsPackage = target.packageName;
            intent.setComponent(new ComponentName(target.packageName, target.name));
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            running = true;
            seenSettings = false;
            stage = 0;
            clickedAt = 0;
            deadline = SystemClock.elapsedRealtime() + 45000;
            scope(settingsPackage);
            Prefs.status(this, "Открываю штатное меню Bluetooth. Проверка сохранённого Home Assistant.");
            startActivity(intent);
            main.postDelayed(tick, 700);
        } catch (RuntimeException e) {
            prefs.edit().putLong("menu_handled", request).apply();
            finish("YaOS отклонила открытие настроек Bluetooth.");
        }
    }

    private static void collect(AccessibilityNodeInfo node, List<String> labels, int[] remaining) {
        if (node == null || remaining[0]-- <= 0 || !node.isVisibleToUser()) return;
        CharSequence value = node.getText();
        if (value != null && value.length() > 0) labels.add(value.toString());
        else {
            value = node.getContentDescription();
            if (value != null && value.length() > 0) labels.add(value.toString());
        }
        for (int i = 0; i < node.getChildCount() && remaining[0] > 0; i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) {
                try { collect(child, labels, remaining); } finally { child.recycle(); }
            }
        }
    }

    private static List<String> labels(AccessibilityNodeInfo root) {
        List<String> result = new ArrayList<>();
        int[] remaining = {1200};
        collect(root, result, remaining);
        // An incomplete tree is not safe for click decisions.
        return remaining[0] <= 0 ? new ArrayList<>() : result;
    }

    private static boolean clickExact(AccessibilityNodeInfo root, String text) {
        List<AccessibilityNodeInfo> candidates = root.findAccessibilityNodeInfosByText(text);
        List<AccessibilityNodeInfo> exact = new ArrayList<>();
        try {
            for (AccessibilityNodeInfo n : candidates) {
                CharSequence raw = n.getText() != null ? n.getText() : n.getContentDescription();
                if (n.isVisibleToUser() && MenuPolicy.normalize(raw).equals(MenuPolicy.normalize(text))) {
                    exact.add(n);
                }
            }
            if (exact.size() != 1) return false;
            AccessibilityNodeInfo node = AccessibilityNodeInfo.obtain(exact.get(0));
            try {
                for (int depth = 0; depth < 5 && node != null; depth++) {
                    if (!node.isVisibleToUser() || !MenuPolicy.safeRow(labels(node), text)) return false;
                    if (node.isEnabled() && node.isClickable()) {
                        return node.performAction(AccessibilityNodeInfo.ACTION_CLICK);
                    }
                    AccessibilityNodeInfo parent = node.getParent();
                    node.recycle();
                    node = parent;
                }
                return false;
            } finally { if (node != null) node.recycle(); }
        } finally { for (AccessibilityNodeInfo n : candidates) n.recycle(); }
    }

    private void step() {
        if (!running) return;
        if (!Prefs.menuEnabled(this)) { finish("Автоподключение выключено"); return; }
        if (SystemClock.elapsedRealtime() > deadline) {
            finish("Штатное меню не подтверждено или не ответило. Никаких дополнительных действий.");
            return;
        }
        AccessibilityNodeInfo root = null;
        try {
            root = getRootInActiveWindow();
            if (root == null) return;
            // Do not inspect content from any other package.
            if (!settingsPackage.contentEquals(root.getPackageName() == null ? "" : root.getPackageName())) {
                if (seenSettings) finish("Настройки закрыты. Автоматизация остановлена.");
                return;
            }
            seenSettings = true;
            MenuPolicy.Screen screen = MenuPolicy.screen(labels(root));
            long now = SystemClock.elapsedRealtime();
            if (stage == 0) {
                if (screen == MenuPolicy.Screen.LIST && selectedBondIsUnique()) {
                    if (!clickExact(root, "Home Assistant")) {
                        finish("Строка Home Assistant не распознана однозначно. Нажатий больше не будет.");
                    } else { stage = 1; clickedAt = now; }
                } else if (screen == MenuPolicy.Screen.DEVICE || screen == MenuPolicy.Screen.CONNECTED) {
                    // A device detail screen was not reached by our validated
                    // list click; do not assume it belongs to the selected bond.
                    finish("Открылась карточка без подтверждённого списка. Подключение не нажимаю.");
                }
            } else if (stage == 1 && now - clickedAt >= 500) {
                if (screen == MenuPolicy.Screen.DEVICE && selectedBondIsUnique()) {
                    if (!clickExact(root, "Подключить")) {
                        finish("Команда «Подключить» не распознана однозначно.");
                    } else {
                        stage = 2;
                        clickedAt = now;
                        Prefs.status(this, "Штатная команда «Подключить» нажата. Ожидаю подтверждения телевизора.");
                    }
                } else if (screen == MenuPolicy.Screen.CONNECTED) {
                    finish("Телевизор показывает подключённый Home Assistant. Проверьте готовность HID в HA.");
                }
            } else if (stage == 2 && now - clickedAt >= 800) {
                if (screen == MenuPolicy.Screen.CONNECTED) {
                    finish("YaOS показывает подключённый Home Assistant. Проверьте 14 клавиш в HA.");
                }
                // Unexpected dialogs, pairing codes and deletion screens:
                // never click anything else and let the bounded attempt expire.
            }
        } catch (RuntimeException e) {
            finish("YaOS не предоставила доступ к нужному элементу меню.");
        } finally {
            if (root != null) root.recycle();
            if (running) main.postDelayed(tick, 800);
        }
    }

    private void finish(String message) {
        running = false;
        main.removeCallbacks(tick);
        scope(null);
        Prefs.status(this, message);
    }

    @Override public void onAccessibilityEvent(AccessibilityEvent event) {
        // Events are not stored or forwarded; bounded reads happen in step().
    }

    @Override public void onInterrupt() {
        if (running) finish("Автоматизация остановлена Android.");
    }

    private void detach() {
        if (active == this) active = null;
        if (prefs != null) {
            prefs.unregisterOnSharedPreferenceChangeListener(listener);
            prefs = null;
        }
        main.removeCallbacksAndMessages(null);
        running = false;
    }

    @Override public boolean onUnbind(Intent intent) {
        detach();
        return super.onUnbind(intent);
    }

    @Override public void onDestroy() {
        detach();
        super.onDestroy();
    }
}
