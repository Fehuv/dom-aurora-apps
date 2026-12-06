package org.domaurora.halink;

import android.annotation.SuppressLint;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCallback;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

/**
 * An ordinary GATT client on the TV. No HID service discovery, CCCD writes,
 * pairing, hidden API calls, adapter resets, input injection or networking.
 * The Android system HID client must establish its own report subscriptions.
 */
@SuppressLint("MissingPermission")
public final class ReconnectService extends Service {
    private static final String CHANNEL = "ha_link";
    private static final int NOTICE = 31;
    static final String STOP = "org.domaurora.halink.STOP";
    private final Handler main = new Handler(Looper.getMainLooper());
    private BluetoothGatt client;
    private int generation, attempts, failures;
    private boolean running, connected;
    private String selected = "";
    private long nextAttempt;
    private final Runnable tick = this::check;
    private final Runnable expire = () -> {
        if (running && client != null && !connected) {
            fail("Истекло время ожидания BLE");
        }
    };

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(
            CHANNEL, "Автоподключение Home Assistant", NotificationManager.IMPORTANCE_LOW));
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            Prefs.get(this).edit().putBoolean("enabled", false).apply();
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!Prefs.enabled(this) || !Prefs.granted(this)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!running) {
            try {
                startForeground(NOTICE, notification("Подготовка Bluetooth"),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
            } catch (RuntimeException e) {
                Prefs.status(this, "Не удалось запустить фоновый сервис");
                stopSelf();
                return START_NOT_STICKY;
            }
            running = true;
            selected = Prefs.peer(this);
            attempts = failures = 0;
            nextAttempt = 0;
            main.post(tick);
        }
        return START_STICKY;
    }

    private Notification notification(String state) {
        PendingIntent open = PendingIntent.getActivity(this, 0,
            new Intent(this, MainActivity.class),
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        PendingIntent stop = PendingIntent.getService(this, 1,
            new Intent(this, ReconnectService.class).setAction(STOP),
            PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_menu_manage)
            .setContentTitle("Home Assistant Link").setContentText(state)
            .setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true)
            .addAction(new Notification.Action.Builder(android.R.drawable.ic_menu_close_clear_cancel, "Выключить", stop).build())
            .build();
    }

    private void publish(String message) {
        Prefs.status(this, message);
        if (running) {
            getSystemService(NotificationManager.class).notify(NOTICE, notification(message));
        }
    }

    private void check() {
        if (!running) return;
        try {
            if (!Prefs.enabled(this) || !Prefs.granted(this)) {
                stopSelf();
                return;
            }
            if (!selected.equals(Prefs.peer(this)) || !BluetoothAdapter.checkBluetoothAddress(selected)) {
                disable("Выберите сохранённый Home Assistant в приложении");
                return;
            }
            BluetoothManager manager = getSystemService(BluetoothManager.class);
            BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
            if (adapter == null) {
                disable("Bluetooth недоступен");
                return;
            }
            if (!adapter.isEnabled()) {
                clearClient();
                publish("Bluetooth ТВ выключен. Ожидаю включения.");
                main.postDelayed(tick, 10000);
                return;
            }
            BluetoothDevice peer = adapter.getRemoteDevice(selected);
            if (peer.getBondState() != BluetoothDevice.BOND_BONDED) {
                disable("Сохранённая пара отсутствует. Новое сопряжение не запускаю.");
                return;
            }
            if (client == null && android.os.SystemClock.elapsedRealtime() >= nextAttempt) {
                attempt(peer);
            }
            main.postDelayed(tick, 5000);
        } catch (SecurityException e) {
            disable("Разрешение Bluetooth отозвано");
        } catch (RuntimeException e) {
            fail("Сбой Bluetooth API");
            main.postDelayed(tick, 5000);
        }
    }

    private void attempt(BluetoothDevice peer) {
        final int request = ++generation;
        final boolean background = RetryPolicy.background(++attempts);
        publish(background
            ? "Фоновый поиск сохранённого Home Assistant"
            : "Прямое подключение к сохранённому Home Assistant");
        BluetoothGattCallback callback = new BluetoothGattCallback() {
            @Override public void onConnectionStateChange(BluetoothGatt source, int status, int state) {
                main.post(() -> result(request, source, status, state));
            }
        };
        try {
            client = peer.connectGatt(this, background, callback, BluetoothDevice.TRANSPORT_LE);
            if (client == null) {
                fail("Android не создал GATT-клиент");
                return;
            }
            main.postDelayed(expire, RetryPolicy.timeout(background));
        } catch (RuntimeException e) {
            fail("Не удалось запросить BLE-соединение");
        }
    }

    private void result(int request, BluetoothGatt source, int status, int state) {
        if (!running || request != generation || source != client) {
            if (source != client) close(source);
            return;
        }
        if (!Prefs.enabled(this) || !Prefs.granted(this)) {
            stopSelf();
            return;
        }
        if (status == BluetoothGatt.GATT_SUCCESS && state == BluetoothProfile.STATE_CONNECTED) {
            connected = true;
            failures = 0;
            main.removeCallbacks(expire);
            publish("BLE-канал установлен. Готовность HID проверяется в HA.");
        } else if (status != BluetoothGatt.GATT_SUCCESS
                || state == BluetoothProfile.STATE_DISCONNECTED) {
            fail("BLE отключён (статус " + status + ")");
        }
    }

    private void fail(String message) {
        clearClient();
        failures = Math.min(failures + 1, 100);
        long delay = RetryPolicy.delay(failures);
        nextAttempt = android.os.SystemClock.elapsedRealtime() + delay;
        publish(message + ". Повтор через " + delay / 1000 + " с.");
    }

    private void clearClient() {
        main.removeCallbacks(expire);
        ++generation;
        connected = false;
        BluetoothGatt old = client;
        client = null;
        close(old);
    }

    private static void close(BluetoothGatt gatt) {
        if (gatt != null) {
            try { gatt.close(); } catch (RuntimeException ignored) {}
        }
    }

    private void disable(String message) {
        Prefs.get(this).edit().putBoolean("enabled", false).apply();
        publish(message);
        stopSelf();
    }

    @Override public void onDestroy() {
        running = false;
        main.removeCallbacksAndMessages(null);
        clearClient();
        stopForeground(STOP_FOREGROUND_REMOVE);
        if (!Prefs.enabled(this)) Prefs.status(this, "Автоподключение выключено");
        super.onDestroy();
    }
}
