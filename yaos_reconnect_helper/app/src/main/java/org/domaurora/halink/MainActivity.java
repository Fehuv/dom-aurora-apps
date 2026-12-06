package org.domaurora.halink;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;

@SuppressLint("MissingPermission")
public final class MainActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private final List<BluetoothDevice> peers = new ArrayList<>();
    private TextView status;
    private Spinner selector;
    private Button toggle;
    private Button reload;
    private final Runnable update = new Runnable() {
        @Override public void run() {
            showStatus();
            main.postDelayed(this, 1500);
        }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        ScrollView scroll = new ScrollView(this);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(40, 30, 40, 30);
        layout.setGravity(Gravity.CENTER_HORIZONTAL);
        scroll.addView(layout);
        TextView heading = new TextView(this);
        heading.setText("Home Assistant Link");
        heading.setTextSize(32);
        layout.addView(heading);
        TextView explanation = new TextView(this);
        explanation.setText("Экспериментальный помощник YaOS. Использует только сохранённую пару Home Assistant, не удаляет её и не подменяет системный HID-пульт.");
        explanation.setTextSize(19);
        layout.addView(explanation);
        selector = new Spinner(this);
        layout.addView(selector, new LinearLayout.LayoutParams(-1, 72));
        toggle = new Button(this);
        toggle.setTextSize(21);
        layout.addView(toggle, new LinearLayout.LayoutParams(-1, 76));
        toggle.setOnClickListener(v -> toggle());
        reload = new Button(this);
        reload.setText("Обновить список");
        layout.addView(reload, new LinearLayout.LayoutParams(-1, 64));
        reload.setOnClickListener(v -> reload());
        status = new TextView(this);
        status.setTextSize(19);
        layout.addView(status);
        setContentView(scroll);
        reload();
        toggle.requestFocus();
    }

    private static boolean isHomeAssistant(String name) {
        return name != null && name.replace(" ", "").toLowerCase(Locale.ROOT).equals("homeassistant");
    }

    private void reload() {
        peers.clear();
        List<String> names = new ArrayList<>();
        if (!Prefs.granted(this)) {
            names.add("Необходимо разрешение «Устройства поблизости»");
        } else {
            try {
                BluetoothManager manager = getSystemService(BluetoothManager.class);
                BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
                if (adapter != null && adapter.isEnabled()) {
                    for (BluetoothDevice peer : adapter.getBondedDevices()) {
                        if (isHomeAssistant(peer.getName()) || isHomeAssistant(peer.getAlias())
                                || peer.getAddress().equals(Prefs.peer(this))) peers.add(peer);
                    }
                }
                peers.sort(Comparator.comparing(BluetoothDevice::getAddress));
                for (BluetoothDevice peer : peers) {
                    String address = peer.getAddress();
                    names.add("Home Assistant · " + address.substring(address.length() - 5));
                }
                if (names.isEmpty()) names.add("Сохранённый Home Assistant не найден");
            } catch (RuntimeException e) {
                peers.clear();
                names.clear();
                names.add("Не удалось прочитать список Bluetooth");
            }
        }
        ArrayAdapter<String> rows = new ArrayAdapter<>(this,
            android.R.layout.simple_spinner_item, names);
        rows.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        selector.setAdapter(rows);
        for (int i = 0; i < peers.size(); i++) {
            if (peers.get(i).getAddress().equals(Prefs.peer(this))) selector.setSelection(i);
        }
        showStatus();
    }

    private void toggle() {
        if (Prefs.enabled(this)) {
            Prefs.get(this).edit().putBoolean("enabled", false).apply();
            stopService(new Intent(this, ReconnectService.class));
            Prefs.status(this, "Автоподключение выключено");
            showStatus();
            return;
        }
        if (!Prefs.granted(this)) {
            requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, 1);
            return;
        }
        if (peers.isEmpty() || selector.getSelectedItemPosition() >= peers.size()) {
            Prefs.status(this, "Сначала выберите уже сопряжённый Home Assistant");
            showStatus();
            return;
        }
        try {
            BluetoothDevice peer = peers.get(selector.getSelectedItemPosition());
            if (peer.getBondState() != BluetoothDevice.BOND_BONDED) {
                reload();
                return;
            }
            Prefs.get(this).edit().putString("peer", peer.getAddress()).putBoolean("enabled", true).apply();
            Prefs.status(this, "Запуск автоподключения…");
            startForegroundService(new Intent(this, ReconnectService.class));
        } catch (RuntimeException e) {
            Prefs.get(this).edit().putBoolean("enabled", false).apply();
            Prefs.status(this, "YaOS не разрешила запуск службы");
        }
        showStatus();
    }

    private void showStatus() {
        boolean enabled = Prefs.enabled(this);
        selector.setEnabled(!enabled);
        toggle.setText(enabled ? "Автоподключение: ВКЛ" : "Автоподключение: ВЫКЛ");
        status.setText(Prefs.get(this).getString("status",
            "Выберите Home Assistant и включите автоподключение"));
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        reload();
        if (code == 1 && Prefs.granted(this) && !peers.isEmpty()) toggle.requestFocus();
    }

    @Override protected void onResume() {
        super.onResume();
        main.removeCallbacks(update);
        main.post(update);
    }

    @Override protected void onPause() {
        main.removeCallbacks(update);
        super.onPause();
    }
}
