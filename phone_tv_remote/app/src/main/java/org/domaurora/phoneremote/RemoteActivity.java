package org.domaurora.phoneremote;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothHidDevice;
import android.bluetooth.BluetoothHidDeviceAppSdpSettings;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/** Foreground-only remote. No network, HA API, root, scan, or pairing reset. */
@SuppressLint("MissingPermission")
public final class RemoteActivity extends Activity {
    private static final String STORE = "local_tv";
    private static final int PERMISSION = 91;
    private static final int CREAM = Color.rgb(249,231,195);
    private static final int GOLD = Color.rgb(223,189,129);
    private static final int INK = Color.rgb(31,35,43);
    private final Handler main = new Handler(Looper.getMainLooper());
    private final List<Button> keys = new ArrayList<>();
    private final ArrayDeque<HidReports.Key> queue = new ArrayDeque<>();
    private TextView status, selected;
    private Button connect, choose;
    private BluetoothAdapter adapter;
    private BluetoothDevice peer;
    private BluetoothHidDevice hid;
    private boolean foreground, requested, pending, registered, connected, bootProtocol, sending;
    private int generation;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        BluetoothManager manager = getSystemService(BluetoothManager.class);
        adapter = manager == null ? null : manager.getAdapter();
        makeUi();
        requested = isConnectIntent(getIntent());
    }
    private static boolean isConnectIntent(Intent i) {
        return i != null && Intent.ACTION_VIEW.equals(i.getAction())
            && i.getData() != null && "aurora-tv".equals(i.getData().getScheme())
            && "connect".equals(i.getData().getHost());
    }
    @Override public void onNewIntent(Intent i) {
        super.onNewIntent(i);
        setIntent(i);
        if (isConnectIntent(i)) {
            if (foreground) begin();
            else requested = true;
        }
    }
    @Override protected void onResume() {
        super.onResume();
        foreground = true;
        updateUi();
        if (requested) {
            requested = false;
            main.post(this::begin);
        }
    }
    @Override protected void onStop() {
        foreground = false;
        stop("Пульт отключён");
        super.onStop();
    }
    @Override protected void onDestroy() {
        stop(null);
        super.onDestroy();
    }
    private boolean granted() {
        return checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED;
    }
    private String stored() { return getSharedPreferences(STORE, MODE_PRIVATE).getString("peer", ""); }
    private int dp(int n) { return Math.round(n * getResources().getDisplayMetrics().density); }
    private GradientDrawable shape(int color) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(color);
        d.setCornerRadius(dp(18));
        d.setStroke(dp(1), Color.rgb(149,113,60));
        return d;
    }
    private Button button(String text) {
        Button b = new Button(this);
        b.setAllCaps(false);
        b.setText(text);
        b.setTextColor(INK);
        b.setTextSize(20);
        b.setBackground(shape(GOLD));
        b.setMinHeight(dp(56));
        b.setPadding(dp(6),dp(8),dp(6),dp(8));
        return b;
    }
    private TextView label(String t, int size) {
        TextView v = new TextView(this);
        v.setText(t);
        v.setTextSize(size);
        v.setTextColor(CREAM);
        v.setGravity(Gravity.CENTER);
        return v;
    }
    private void add(LinearLayout l, android.view.View v, int height) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, height < 0 ? height : dp(height));
        lp.topMargin = dp(8); lp.bottomMargin = dp(4);
        l.addView(v,lp);
    }
    private void makeUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(INK);
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setPadding(dp(20),dp(20),dp(20),dp(20));
        scroll.addView(column);
        add(column,label("Aurora · ТВ",29),-2);
        selected = label("Телевизор не выбран",17);
        add(column,selected,-2);
        connect = button("Подключить");
        connect.setOnClickListener(v -> begin());
        add(column,connect,60);
        status = label("Прямое Bluetooth-подключение",17);
        add(column,status,-2);
        row(column,new String[]{"↑"},new HidReports.Key[]{HidReports.Key.UP});
        row(column,new String[]{"←","OK","→"},new HidReports.Key[]{HidReports.Key.LEFT,HidReports.Key.OK,HidReports.Key.RIGHT});
        row(column,new String[]{"↓"},new HidReports.Key[]{HidReports.Key.DOWN});
        row(column,new String[]{"Назад","Домой","Меню"},new HidReports.Key[]{HidReports.Key.BACK,HidReports.Key.HOME,HidReports.Key.MENU});
        row(column,new String[]{"−","Без звука","+"},new HidReports.Key[]{HidReports.Key.QUIETER,HidReports.Key.MUTE,HidReports.Key.LOUDER});
        row(column,new String[]{"Пауза / ▶"},new HidReports.Key[]{HidReports.Key.PLAY});
        choose = button("Выбрать другой ТВ");
        choose.setTextSize(15);
        choose.setOnClickListener(v -> select(false));
        add(column,choose,48);
        add(column,label("Телефон → ТВ · без сервера HA",14),-2);
        setContentView(scroll);
        updateUi();
    }
    private void row(LinearLayout column,String[] titles,HidReports.Key[] reports) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER);
        for (int i=0;i<titles.length;i++) {
            Button b = button(titles[i]);
            HidReports.Key key = reports[i];
            b.setTag(key);
            b.setOnClickListener(v -> send(key));
            keys.add(b);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0,dp(64),1);
            lp.setMargins(dp(4),dp(4),dp(4),dp(4));
            row.addView(b,lp);
        }
        add(column,row,-2);
    }
    private void note(String text) { if (status != null) status.setText(text); }
    private void updateUi() {
        if (connect == null) return;
        connect.setEnabled(!pending && !connected);
        connect.setText(connected ? "Подключено" : pending ? "Подключение…" : "Подключить");
        connect.setAlpha(connected ? 0.8f : 1f);
        choose.setEnabled(!pending && !connected);
        for (Button b : keys) {
            HidReports.Key key = (HidReports.Key)b.getTag();
            boolean enabled = connected && (!bootProtocol || key.id == HidReports.KEYBOARD || key == HidReports.Key.OK);
            b.setEnabled(enabled);
            b.setAlpha(enabled ? 1f : .45f);
        }
        String title = stored().isEmpty() ? "Телевизор не выбран" : "Сохранённый телевизор";
        if (granted() && peer != null) {
            try { if (peer.getName()!=null) title=peer.getName(); } catch (RuntimeException ignored) {}
        }
        selected.setText(title);
    }
    private List<BluetoothDevice> bonded() {
        List<BluetoothDevice> list = new ArrayList<>(adapter.getBondedDevices());
        list.sort(Comparator.comparing(d -> d.getName() == null ? d.getAddress() : d.getName()));
        return list;
    }
    private void select(boolean startAfter) {
        if (!foreground || pending || connected) return;
        if (!granted()) { requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, PERMISSION); return; }
        try {
            if (adapter == null || !adapter.isEnabled()) { note("Включите Bluetooth на телефоне."); return; }
            List<BluetoothDevice> devices = bonded();
            if (devices.isEmpty()) { note("Нет сохранённых Bluetooth-устройств. Сначала сопрягите телевизор."); return; }
            String[] labels = new String[devices.size()];
            for(int i=0;i<labels.length;i++){
                BluetoothDevice d=devices.get(i);
                labels[i]=(d.getName()==null?"Bluetooth":d.getName())+" · "+d.getAddress();
            }
            new AlertDialog.Builder(this).setTitle("Один раз выберите свой телевизор")
                .setItems(labels,(dialog,index)->{
                    if(!foreground)return;
                    peer=devices.get(index);
                    getSharedPreferences(STORE,MODE_PRIVATE).edit().putString("peer",peer.getAddress()).apply();
                    updateUi();
                    if(startAfter)begin();
                }).setNegativeButton("Отмена",null).show();
        } catch(RuntimeException e) { note("Не удалось прочитать список Bluetooth."); }
    }
    private void begin() {
        if (!foreground || pending || connected) return;
        if (!granted()) { requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, PERMISSION); return; }
        try {
            if(adapter==null||!adapter.isEnabled()){note("Включите Bluetooth на телефоне.");return;}
            peer=null;
            for(BluetoothDevice d:bonded())if(d.getAddress().equals(stored())&&d.getBondState()==BluetoothDevice.BOND_BONDED){peer=d;break;}
            if(peer==null){select(true);return;}
            pending=true;
            final int run=++generation;
            note("Подключаю Bluetooth HID…");
            updateUi();
            boolean ok=adapter.getProfileProxy(this,new BluetoothProfile.ServiceListener(){
                @Override public void onServiceConnected(int profile,BluetoothProfile proxy){
                    main.post(()->{
                        if(profile!=BluetoothProfile.HID_DEVICE)return;
                        if(run!=generation||!foreground){
                            try{adapter.closeProfileProxy(profile,proxy);}catch(RuntimeException ignored){}
                            return;
                        }
                        hid=(BluetoothHidDevice)proxy;
                        register(run);
                    });
                }
                @Override public void onServiceDisconnected(int profile){
                    main.post(()->{if(run==generation)stop("Системный Bluetooth HID отключён.");});
                }
            },BluetoothProfile.HID_DEVICE);
            if(!ok){stop("Android не предоставил профиль HID.");return;}
            main.postDelayed(()->{
                if(run==generation&&pending)stop("Нет HID-соединения. Проверьте ТВ и закройте другой Bluetooth-пульт.");
            },20000);
        }catch(RuntimeException e){stop("Не удалось запустить Bluetooth HID.");}
    }
    @Override public void onRequestPermissionsResult(int code,String[] permissions,int[] results){
        super.onRequestPermissionsResult(code,permissions,results);
        if(code==PERMISSION){if(granted())begin();else note("Разрешение Bluetooth не выдано.");}
    }
    private void register(int run){
        try {
            BluetoothHidDeviceAppSdpSettings sdp=new BluetoothHidDeviceAppSdpSettings(
                "Aurora TV Remote","Local keyboard and remote","Aurora",
                (byte)(BluetoothHidDevice.SUBCLASS1_KEYBOARD|BluetoothHidDevice.SUBCLASS2_REMOTE_CONTROL),
                HidReports.DESCRIPTOR);
            if(!hid.registerApp(sdp,null,null,getMainExecutor(),new BluetoothHidDevice.Callback(){
                @Override public void onAppStatusChanged(BluetoothDevice pluggedDevice,boolean active){
                    if(run!=generation||!foreground)return;
                    if(!active){stop("Android не зарегистрировал HID. Закройте другой Bluetooth-пульт.");return;}
                    if(registered)return;
                    registered=true;
                    try{
                        for(BluetoothDevice d:hid.getConnectedDevices()){
                            if(!d.equals(peer)){stop("Активен другой Bluetooth-хост.");return;}
                        }
                        if(hid.getConnectionState(peer)==BluetoothProfile.STATE_CONNECTED){markConnected();return;}
                        if(hid.getConnectionState(peer)==BluetoothProfile.STATE_CONNECTING)return;
                        if(!hid.connect(peer))stop("Запрос подключения отклонён Android.");
                    }catch(RuntimeException e){stop("Ошибка подключения к ТВ.");}
                }
                @Override public void onConnectionStateChanged(BluetoothDevice device,int state){
                    if(run!=generation||!foreground)return;
                    if(!device.equals(peer)){
                        if(state==BluetoothProfile.STATE_CONNECTED)stop("Подключился другой хост. Команды не отправляю.");
                        return;
                    }
                    if(state==BluetoothProfile.STATE_CONNECTED&&registered)markConnected();
                    else if(state==BluetoothProfile.STATE_DISCONNECTED&&(connected||registered))stop("ТВ отключён. Нажмите «Подключить».");
                }
                @Override public void onSetProtocol(BluetoothDevice device,byte protocol){
                    if(run!=generation||!device.equals(peer))return;
                    bootProtocol=protocol==0;
                    updateUi();
                    if(connected)note(bootProtocol?"Клавиатура подключена (режим Boot).":"Пульт подключён напрямую");
                }
                @Override public void onGetReport(BluetoothDevice device,byte type,byte id,int size){
                    if(run!=generation||!device.equals(peer)||hid==null)return;
                    try{
                        byte[] report=null;
                        if(type==1&&id==1)report=new byte[8];
                        else if(type==1&&id==2&&!bootProtocol)report=new byte[2];
                        else if(type==2&&id==1)report=new byte[1];
                        if(report!=null)hid.replyReport(device,type,id,report);
                        else hid.reportError(device,BluetoothHidDevice.ERROR_RSP_INVALID_RPT_ID);
                    }catch(RuntimeException ignored){}
                }
                @Override public void onSetReport(BluetoothDevice device,byte type,byte id,byte[] data){
                    if(run!=generation||!device.equals(peer)||hid==null)return;
                    try {
                        hid.reportError(device,(type==2&&id==1&&data!=null&&data.length==1)
                            ? (byte)0 : BluetoothHidDevice.ERROR_RSP_INVALID_PARAM);
                    }catch(RuntimeException ignored){}
                }
                @Override public void onVirtualCableUnplug(BluetoothDevice device){
                    if(run==generation&&device.equals(peer))stop("Телевизор удалил сопряжение.");
                }
            }))stop("HID занят или недоступен. Закройте другой Bluetooth-пульт.");
        }catch(RuntimeException e){stop("Не удалось зарегистрировать пульт.");}
    }
    private void markConnected(){
        pending=false;connected=true;
        note("Пульт подключён напрямую");
        updateUi();
    }
    private void send(HidReports.Key key){
        if(!foreground||!connected||hid==null||queue.size()>=4)return;
        if(bootProtocol&&key==HidReports.Key.OK)key=HidReports.Key.ENTER;
        if(bootProtocol&&key.id!=HidReports.KEYBOARD)return;
        queue.add(key); next();
    }
    private void next(){
        if(sending||!connected||hid==null||queue.isEmpty())return;
        final HidReports.Key key=queue.remove();
        if(bootProtocol&&key.id!=HidReports.KEYBOARD){next();return;}
        final int run=generation;
        try{
            if(hid.getConnectionState(peer)!=BluetoothProfile.STATE_CONNECTED||!hid.sendReport(peer,key.id,key.down())){
                stop("Команда не передана: соединение потеряно.");return;
            }
            sending=true;
            main.postDelayed(()->{
                if(run!=generation||hid==null||!connected)return;
                try{
                    if(!hid.sendReport(peer,key.id,key.up())){stop("Не удалось отпустить клавишу.");return;}
                    sending=false;next();
                }catch(RuntimeException e){stop("Связь с ТВ потеряна.");}
            },65);
        }catch(RuntimeException e){stop("Связь с ТВ потеряна.");}
    }
    private void stop(String message){
        ++generation;
        main.removeCallbacksAndMessages(null);
        BluetoothHidDevice old=hid;
        hid=null;queue.clear();sending=false;pending=false;connected=false;registered=false;bootProtocol=false;
        if(old!=null){
            try{
                if(granted()&&peer!=null&&old.getConnectionState(peer)==BluetoothProfile.STATE_CONNECTED){
                    old.sendReport(peer,1,new byte[8]);old.sendReport(peer,2,new byte[2]);
                    old.disconnect(peer);
                }
            }catch(RuntimeException ignored){}
            try{old.unregisterApp();}catch(RuntimeException ignored){}
            try{adapter.closeProfileProxy(BluetoothProfile.HID_DEVICE,old);}catch(RuntimeException ignored){}
        }
        if(message!=null)note(message);
        updateUi();
    }
}
