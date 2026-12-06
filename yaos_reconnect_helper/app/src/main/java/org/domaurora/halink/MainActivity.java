package org.domaurora.halink;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;

@SuppressLint("MissingPermission")
public final class MainActivity extends Activity {
    private static final int REQUEST_NEARBY = 1;
    private static final int BG = Color.rgb(14, 25, 38);
    private static final int TEXT = Color.rgb(244, 249, 253);
    private static final int MUTED = Color.rgb(191, 210, 224);
    private final Handler main = new Handler(Looper.getMainLooper());
    private final List<BluetoothDevice> peers = new ArrayList<>();
    private TextView status;
    private TextView explanation;
    private TextView accessDiagnostic;
    private Button selector;
    private Button toggle;
    private Button reload;
    private String selected = "";
    private String listMessage = "";
    private boolean requesting;
    private final Runnable update = new Runnable() {
        @Override public void run() {
            showStatus();
            main.postDelayed(this, 1500);
        }
    };

    private int dp(float value) {
        return Math.round(TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics()));
    }

    private GradientDrawable surface(int fill, int stroke, int strokeDp) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(fill);
        shape.setCornerRadius(dp(12));
        shape.setStroke(dp(strokeDp), stroke);
        return shape;
    }

    private Button action(String title) {
        Button b = new Button(this);
        b.setText(title);
        b.setAllCaps(false);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 20);
        b.setGravity(Gravity.CENTER);
        b.setSingleLine(false);
        b.setPadding(dp(20), dp(14), dp(20), dp(14));
        b.setMinHeight(dp(64));
        b.setMinimumHeight(dp(64));
        b.setFocusable(true);
        b.setFocusableInTouchMode(false);
        StateListDrawable backgrounds = new StateListDrawable();
        backgrounds.addState(new int[]{-android.R.attr.state_enabled},
            surface(Color.rgb(34, 48, 62), Color.rgb(67, 83, 98), 1));
        backgrounds.addState(new int[]{android.R.attr.state_pressed},
            surface(Color.rgb(27, 128, 163), Color.WHITE, 3));
        backgrounds.addState(new int[]{android.R.attr.state_focused},
            surface(Color.rgb(0, 105, 150), Color.WHITE, 3));
        backgrounds.addState(new int[]{},
            surface(Color.rgb(40, 66, 88), Color.rgb(103, 137, 161), 1));
        b.setBackground(backgrounds);
        b.setBackgroundTintList(null);
        b.setTextColor(new ColorStateList(new int[][]{
            new int[]{-android.R.attr.state_enabled}, new int[]{}
        }, new int[]{MUTED, TEXT}));
        b.setId(View.generateViewId());
        return b;
    }

    private void addAction(LinearLayout layout, Button b) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(12);
        layout.addView(b, lp);
    }

    private TextView label(String value, int sp, int color) {
        TextView t = new TextView(this);
        t.setText(value);
        t.setTextSize(TypedValue.COMPLEX_UNIT_SP, sp);
        t.setTextColor(color);
        t.setLineSpacing(dp(2), 1f);
        return t;
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        // Never start the old ordinary GATT client in the new menu mode.
        Prefs.get(this).edit().putBoolean("enabled", false).apply();
        selected = state == null ? Prefs.peer(this) : state.getString("selected", Prefs.peer(this));
        requesting = state != null && state.getBoolean("requesting", false);

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(BG);
        scroll.setClipToPadding(false);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(dp(40), dp(28), dp(40), dp(28));
        layout.setGravity(Gravity.TOP | Gravity.START);
        scroll.addView(layout, new ScrollView.LayoutParams(
            ScrollView.LayoutParams.MATCH_PARENT, ScrollView.LayoutParams.WRAP_CONTENT));

        layout.addView(label("Home Assistant Link · 0.2.1", 32, TEXT));
        explanation = label("Подключение сохранённого пульта Home Assistant", 19, MUTED);
        LinearLayout.LayoutParams explanationLp = new LinearLayout.LayoutParams(-1, -2);
        explanationLp.topMargin = dp(10);
        explanationLp.bottomMargin = dp(14);
        layout.addView(explanation, explanationLp);

        toggle = action("Разрешить Bluetooth");
        toggle.setOnClickListener(v -> toggle());
        addAction(layout, toggle);
        selector = action("Выбрать Home Assistant");
        selector.setOnClickListener(v -> choosePeer());
        addAction(layout, selector);
        reload = action("Обновить список");
        reload.setOnClickListener(v -> reload());
        addAction(layout, reload);

        status = label("", 20, TEXT);
        LinearLayout.LayoutParams statusLp = new LinearLayout.LayoutParams(-1, -2);
        statusLp.topMargin = dp(24);
        layout.addView(status, statusLp);
        accessDiagnostic = label("", 17, MUTED);
        LinearLayout.LayoutParams diagLp = new LinearLayout.LayoutParams(-1, -2);
        diagLp.topMargin = dp(12);
        layout.addView(accessDiagnostic, diagLp);
        setContentView(scroll);
        reload();
        toggle.requestFocus();

        if (!Prefs.granted(this) && !requesting && !Prefs.get(this).getBoolean("nearby_asked", false)) {
            main.post(() -> {
                if (!isFinishing() && !Prefs.granted(this)) requestNearby(false);
            });
        }
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        out.putString("selected", selected);
        out.putBoolean("requesting", requesting);
        super.onSaveInstanceState(out);
    }

    private static boolean isHomeAssistant(String name) {
        return name != null && name.replace(" ", "").toLowerCase(Locale.ROOT).equals("homeassistant");
    }

    private void requestNearby(boolean explicit) {
        if (requesting || Prefs.granted(this)) return;
        if (explicit && Prefs.get(this).getBoolean("nearby_asked", false)
                && !shouldShowRequestPermissionRationale(Manifest.permission.BLUETOOTH_CONNECT)) {
            try {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
            } catch (RuntimeException e) {
                Prefs.status(this, "Откройте настройки ТВ → Приложения → Home Assistant Link → Разрешения.");
                showStatus();
            }
            return;
        }
        requesting = true;
        Prefs.get(this).edit().putBoolean("nearby_asked", true).apply();
        try {
            requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, REQUEST_NEARBY);
        } catch (RuntimeException e) {
            requesting = false;
            Prefs.status(this, "YaOS не открыла запрос разрешения. Выдайте доступ в настройках приложения.");
            showStatus();
        }
    }

    private BluetoothDevice selectedPeer() {
        for (BluetoothDevice peer : peers) {
            if (peer.getAddress().equals(selected)) return peer;
        }
        return null;
    }

    private String peerLabel(BluetoothDevice peer) {
        String address = peer.getAddress();
        return "Home Assistant · " + address.substring(address.length() - 5);
    }

    private void reload() {
        peers.clear();
        listMessage = "";
        if (!Prefs.granted(this)) {
            listMessage = "Разрешите доступ к устройствам поблизости";
        } else {
            try {
                BluetoothManager manager = getSystemService(BluetoothManager.class);
                BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
                if (adapter == null || !adapter.isEnabled()) {
                    listMessage = "Bluetooth телевизора выключен";
                } else {
                    for (BluetoothDevice peer : adapter.getBondedDevices()) {
                        if (isHomeAssistant(peer.getName()) || isHomeAssistant(peer.getAlias())
                                || peer.getAddress().equals(Prefs.peer(this))) peers.add(peer);
                    }
                    peers.sort(Comparator.comparing(BluetoothDevice::getAddress));
                    if (Prefs.menuEnabled(this)) selected = Prefs.peer(this);
                    if (selectedPeer() == null && !Prefs.menuEnabled(this)) {
                        selected = peers.size() == 1 ? peers.get(0).getAddress() : "";
                    }
                    if (peers.isEmpty()) listMessage = "Сохранённый Home Assistant не найден";
                }
            } catch (RuntimeException e) {
                peers.clear();
                listMessage = "Не удалось прочитать список Bluetooth";
            }
        }
        showStatus();
    }

    private void choosePeer() {
        if (Prefs.menuEnabled(this) || peers.isEmpty()) return;
        String[] names = new String[peers.size()];
        int checked = -1;
        for (int i = 0; i < peers.size(); i++) {
            names[i] = peerLabel(peers.get(i));
            if (peers.get(i).getAddress().equals(selected)) checked = i;
        }
        new AlertDialog.Builder(this).setTitle("Сохранённые устройства")
            .setSingleChoiceItems(names, checked, (dialog, which) -> {
                selected = peers.get(which).getAddress();
                dialog.dismiss();
                showStatus();
                toggle.requestFocus();
            }).setNegativeButton("Отмена", null).show();
    }

    private void toggle() {
        if (Prefs.menuEnabled(this)) {
            Prefs.get(this).edit().putBoolean("menu_enabled", false).apply();
            Prefs.status(this, "Автоподключение выключено");
            reload();
            return;
        }
        if (!Prefs.granted(this)) {
            requestNearby(true);
            return;
        }
        BluetoothDevice peer = selectedPeer();
        if (peer == null) {
            Prefs.status(this, "Сначала выберите уже сопряжённый Home Assistant");
            reload();
            return;
        }
        try {
            if (peer.getBondState() != BluetoothDevice.BOND_BONDED) {
                reload();
                return;
            }
            if (!Prefs.menuAccess(this)) {
                new AlertDialog.Builder(this).setTitle("Служба управления меню ещё не запущена")
                    .setMessage(Prefs.menuDiagnostics(this) + "\n\nAndroid должен разрешить службу Home Assistant Link. Она ограничена штатным меню Bluetooth и сохранённым пультом. Если прошивка показывает запрет ограниченных настроек, приложение не может снять его самостоятельно. Используйте только штатные настройки Android.")
                    .setPositiveButton("Открыть настройки", (dialog, which) -> {
                        try {
                            startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS));
                        } catch (RuntimeException e) {
                            Prefs.status(this, "Откройте настройки ТВ → Специальные возможности → Home Assistant Link.");
                            showStatus();
                        }
                    }).setNeutralButton("Настройки приложения", (dialog, which) -> {
                        try {
                            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                Uri.parse("package:" + getPackageName())));
                        } catch (RuntimeException e) {
                            Prefs.status(this, "YaOS не предоставляет страницу приложения.");
                            showStatus();
                        }
                    }).setNegativeButton("Отмена", null).show();
                return;
            }
            Prefs.get(this).edit().putString("peer", peer.getAddress())
                .putBoolean("menu_enabled", true).apply();
            Prefs.status(this, "Запускаю проверку штатного меню YaOS…");
            Prefs.requestMenu(this, false);
        } catch (RuntimeException e) {
            Prefs.get(this).edit().putBoolean("menu_enabled", false).apply();
            Prefs.status(this, "YaOS не разрешила запуск автоматизации");
        }
        showStatus();
    }

    private void showStatus() {
        boolean enabled = Prefs.menuEnabled(this);
        boolean granted = Prefs.granted(this);
        boolean bound = Prefs.menuAccess(this);
        Boolean configured = Prefs.menuConfigured(this);
        BluetoothDevice peer = selectedPeer();
        accessDiagnostic.setText(Prefs.menuDiagnostics(this));
        explanation.setText(!granted
            ? "Разрешите Bluetooth. Затем выберите сохранённый пульт."
            : "Автоматически открывает штатное меню Bluetooth и подключает сохранённый Home Assistant при запуске ТВ.");
        toggle.setText(enabled ? (bound ? "Автоподключение: ВКЛ · Выключить" : "Служба недоступна · Выключить")
            : !granted ? "Разрешить Bluetooth"
            : bound ? "Включить автоподключение"
            : Boolean.TRUE.equals(configured) ? "Служба разрешена, но не запущена"
            : "Разрешить управление меню");
        toggle.setEnabled(enabled || !granted || peer != null);
        selector.setEnabled(granted && !enabled && !peers.isEmpty());
        selector.setText(peer != null ? peerLabel(peer)
            : listMessage.isEmpty() ? "Выбрать Home Assistant" : listMessage);
        reload.setEnabled(granted);
        reload.setText("Обновить список");
        String current = Prefs.get(this).getString("status", "");
        if (!granted) {
            status.setText("Для запуска требуется разрешение «Устройства поблизости»."
                + (current.isEmpty() ? "" : "\n" + current));
        } else if (!enabled && !listMessage.isEmpty()) {
            status.setText(listMessage + "\nСопряжение не удаляется. Проверьте раздел «Пульты и аксессуары» телевизора.");
        } else {
            status.setText(current.isEmpty()
                ? "Выберите Home Assistant и включите автоподключение" : current);
        }
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code != REQUEST_NEARBY) return;
        requesting = false;
        if (Prefs.granted(this)) {
            Prefs.status(this, "Доступ Bluetooth разрешён");
        } else {
            Prefs.status(this, "Разрешение не выдано. Повторите запрос или откройте настройки приложения.");
        }
        reload();
        if (toggle.isEnabled()) toggle.requestFocus();
        else if (selector.isEnabled()) selector.requestFocus();
        else if (reload.isEnabled()) reload.requestFocus();
    }

    @Override protected void onResume() {
        super.onResume();
        reload();
        main.removeCallbacks(update);
        main.post(update);
    }

    @Override protected void onPause() {
        main.removeCallbacks(update);
        super.onPause();
    }
}
