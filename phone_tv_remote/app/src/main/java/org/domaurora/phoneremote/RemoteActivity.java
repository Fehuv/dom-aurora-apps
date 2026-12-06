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
import android.content.pm.PackageManager;
import android.net.http.SslError;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import androidx.webkit.JavaScriptReplyProxy;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Native HID controller behind the existing HA kitchen remote, no second remote UI. */
@SuppressLint("MissingPermission")
public final class RemoteActivity extends Activity {
    private static final String STORE="local_tv";
    private static final int PERMISSION=91;
    private static final Map<String,HidReports.Key> KEYS=Map.ofEntries(
        Map.entry("up",HidReports.Key.UP),Map.entry("down",HidReports.Key.DOWN),
        Map.entry("left",HidReports.Key.LEFT),Map.entry("right",HidReports.Key.RIGHT),
        Map.entry("ok",HidReports.Key.OK),Map.entry("back",HidReports.Key.BACK),
        Map.entry("home",HidReports.Key.HOME),Map.entry("menu",HidReports.Key.MENU),
        Map.entry("volume_up",HidReports.Key.LOUDER),Map.entry("volume_down",HidReports.Key.QUIETER),
        Map.entry("mute",HidReports.Key.MUTE),Map.entry("play_pause",HidReports.Key.PLAY),
        Map.entry("next",HidReports.Key.NEXT),Map.entry("previous",HidReports.Key.PREVIOUS));
    private final Handler main=new Handler(Looper.getMainLooper());
    private BluetoothAdapter adapter;
    private BluetoothDevice peer;
    private BluetoothHidDevice hid;
    private WebView web;
    private BridgeScope scope;
    private AlertDialog chooser;
    private boolean foreground,sessionRequested,pending,registered,registerIssued,connected,bootProtocol,sending,selecting,permissionPending;
    private int generation;
    private String message="Пульт Pixel не подключён";
    private JavaScriptReplyProxy pressReply;
    private int pressId;

    @Override public void onCreate(Bundle saved){
        super.onCreate(saved);
        BluetoothManager manager=getSystemService(BluetoothManager.class);
        adapter=manager==null?null:manager.getAdapter();
        BridgeScope old=BridgeScope.parse(getSharedPreferences(STORE,MODE_PRIVATE).getString("server",""));
        if(old==null)configure();else openDashboard(old);
    }
    @Override protected void onResume(){super.onResume();foreground=true;}
    @Override protected void onStop(){foreground=false;stop("Пульт отключён");super.onStop();}
    @Override protected void onDestroy(){
        stop(null);
        if(web!=null){web.stopLoading();web.destroy();web=null;}
        super.onDestroy();
    }
    @Override public void onBackPressed(){if(web!=null&&web.canGoBack()){web.goBack();return;}super.onBackPressed();}
    private boolean granted(){return checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)==PackageManager.PERMISSION_GRANTED;}
    private String stored(){return getSharedPreferences(STORE,MODE_PRIVATE).getString("peer","");}
    private boolean activePage(){return foreground&&web!=null&&scope!=null&&scope.dashboard(web.getUrl());}
    private void note(String text){message=text;}
    private void updateUi(){}

    private void configure(){
        LinearLayout l=new LinearLayout(this);l.setOrientation(LinearLayout.VERTICAL);
        int p=Math.round(24*getResources().getDisplayMetrics().density);l.setPadding(p,p,p,p);
        TextView tip=new TextView(this);tip.setText("Введите адрес вашего HA без пути, например http://192.168.1.10:8123. Предпочтителен HTTPS.");l.addView(tip);
        EditText url=new EditText(this);url.setSingleLine(true);url.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);
        url.setText(getSharedPreferences(STORE,MODE_PRIVATE).getString("server",""));l.addView(url);
        AlertDialog d=new AlertDialog.Builder(this).setTitle("Адрес Home Assistant").setView(l)
            .setPositiveButton("Аврора",null).setNeutralButton("Графиня",null)
            .setNegativeButton("Отмена",(dlg,w)->finish()).setCancelable(false).create();
        d.setOnShowListener(v->{
            d.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(b->chooseServer(d,url,"/aurora-palace-lab/demo"));
            d.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(b->chooseServer(d,url,"/grafinia-palace/home"));
        });d.show();
    }
    private void chooseServer(AlertDialog dialog,EditText field,String path){
        BridgeScope chosen=BridgeScope.parse(field.getText().toString());
        if(chosen==null){field.setError("Нужен HTTPS или локальный HTTP без пути");return;}
        Runnable commit=()->{
            getSharedPreferences(STORE,MODE_PRIVATE).edit().putString("server",chosen.origin).putString("dashboard",path).apply();
            dialog.dismiss();openDashboard(chosen);
        };
        if(chosen.origin.startsWith("http://")){
            new AlertDialog.Builder(this).setTitle("Локальная сеть без HTTPS")
                .setMessage("Только для доверенной домашней сети. Вход и страница HA передаются без шифрования.")
                .setPositiveButton("Открыть",(v,w)->commit.run()).setNegativeButton("Отмена",null).show();
        }else commit.run();
    }
    private void openDashboard(BridgeScope chosen){
        scope=chosen;
        if(!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)
            ||!WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)){
            new AlertDialog.Builder(this).setMessage("Android WebView не поддерживает локальный мост. Обновите Android System WebView.")
                .setPositiveButton("Закрыть",(v,w)->finish()).show();return;
        }
        try{
            String js;
            try(InputStream in=getAssets().open("phone-bridge.js")){
                java.io.ByteArrayOutputStream out=new java.io.ByteArrayOutputStream();byte[] buf=new byte[4096];int n;
                while((n=in.read(buf))!=-1)out.write(buf,0,n);
                js=new String(out.toByteArray(),StandardCharsets.UTF_8);
            }
            web=new WebView(this);
            WebSettings settings=web.getSettings();
            settings.setJavaScriptEnabled(true);settings.setDomStorageEnabled(true);
            settings.setAllowFileAccess(false);settings.setAllowContentAccess(false);
            settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);settings.setSupportMultipleWindows(false);
            CookieManager.getInstance().setAcceptCookie(true);CookieManager.getInstance().setAcceptThirdPartyCookies(web,false);
            web.setWebViewClient(new WebViewClient(){
                @Override public boolean shouldOverrideUrlLoading(WebView v,WebResourceRequest r){return r.isForMainFrame()&&!scope.sameOrigin(r.getUrl().toString());}
                @Override public void onReceivedSslError(WebView v,SslErrorHandler h,SslError e){h.cancel();}
                @Override public void onPageStarted(WebView v,String url,android.graphics.Bitmap icon){
                    stop("Страница обновлена. Нажмите «Подключить».");
                    if(!scope.sameOrigin(url))v.stopLoading();
                }
                @Override public void doUpdateVisitedHistory(WebView v,String url,boolean reload){if(!scope.dashboard(url))stop("Пульт закрыт");}
            });
            WebViewCompat.addWebMessageListener(web,"AuroraPhoneHid",Set.of(scope.origin),
                (view,data,sourceOrigin,isMainFrame,reply)->{
                    if(view==web&&isMainFrame&&scope.sameOrigin(sourceOrigin.toString())&&activePage())handle(data.getData(),reply);
                });
            WebViewCompat.addDocumentStartJavaScript(web,js,Set.of(scope.origin));
            setContentView(web);
            String path=getSharedPreferences(STORE,MODE_PRIVATE).getString("dashboard","/aurora-palace-lab/demo");
            if(!scope.dashboard(scope.origin+path))path="/aurora-palace-lab/demo";
            web.loadUrl(scope.origin+path);
        }catch(Exception e){
            if(web!=null){web.destroy();web=null;}
            new AlertDialog.Builder(this).setMessage("Не удалось открыть HA с локальным мостом.")
                .setPositiveButton("Настройки",(v,w)->configure()).setNegativeButton("Закрыть",(v,w)->finish()).show();
        }
    }
    private void handle(String data,JavaScriptReplyProxy reply){
        if(data==null||data.length()>512)return;
        int id=-1;
        try{
            JSONObject request=new JSONObject(data);id=request.getInt("id");if(id<1)return;
            String op=request.getString("op");
            if(op.equals("key")){
                if(request.length()!=3){respond(reply,id,false);return;}
                HidReports.Key key=KEYS.get(request.getString("key"));
                if(key==null){respond(reply,id,false);return;}
                send(key,reply,id);return;
            }
            if(request.length()!=2){respond(reply,id,false);return;}
            switch(op){
                case "status":respond(reply,id,true);break;
                case "connect":sessionRequested=true;begin();respond(reply,id,true);break;
                case "disconnect":stop("Пульт закрыт");respond(reply,id,true);break;
                default:respond(reply,id,false);
            }
        }catch(Exception e){if(id>0)respond(reply,id,false);}
    }
    private boolean ready(){
        if(!sessionRequested||!activePage()||!connected||!registered||hid==null||peer==null||!granted())return false;
        try{return hid.getConnectionState(peer)==BluetoothProfile.STATE_CONNECTED;}catch(RuntimeException e){return false;}
    }
    private void respond(JavaScriptReplyProxy reply,int id,boolean ok){
        if(reply==null)return;
        try{
            boolean actual=ready();JSONArray keys=new JSONArray();
            if(actual)for(Map.Entry<String,HidReports.Key> e:KEYS.entrySet())
                if(!bootProtocol||e.getValue().id==HidReports.KEYBOARD||e.getValue()==HidReports.Key.OK)keys.put(e.getKey());
            reply.postMessage(new JSONObject().put("id",id).put("ok",ok)
                .put("state",actual?"connected":pending||selecting||permissionPending?"connecting":"disconnected")
                .put("keys",keys).put("message",message).toString());
        }catch(Exception ignored){}
    }
    private List<BluetoothDevice> bonded() {
        List<BluetoothDevice> list = new ArrayList<>(adapter.getBondedDevices());
        list.sort(Comparator.comparing(d -> d.getName() == null ? d.getAddress() : d.getName()));
        return list;
    }
    private void select(boolean startAfter) {
        if (!activePage() || !sessionRequested || pending || connected || selecting || permissionPending) return;
        if (!granted()) { permissionPending=true;note("Разрешите Bluetooth на Pixel");requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, PERMISSION);return; }
        try {
            if (adapter == null || !adapter.isEnabled()) { note("Включите Bluetooth на телефоне."); return; }
            List<BluetoothDevice> devices = bonded();
            if (devices.isEmpty()) { note("Нет сохранённых Bluetooth-устройств. Сначала сопрягите телевизор."); return; }
            String[] labels = new String[devices.size()];
            for(int i=0;i<labels.length;i++){
                BluetoothDevice d=devices.get(i);
                labels[i]=(d.getName()==null?"Bluetooth":d.getName())+" · "+d.getAddress();
            }
            selecting=true;
            note("Выберите кухонный ТВ на Pixel");
            chooser=new AlertDialog.Builder(this).setTitle("Один раз выберите кухонный телевизор")
                .setItems(labels,(dialog,index)->{
                    selecting=false;chooser=null;
                    if(!activePage()||!sessionRequested)return;
                    peer=devices.get(index);
                    getSharedPreferences(STORE,MODE_PRIVATE).edit().putString("peer",peer.getAddress()).apply();
                    if(startAfter)begin();
                }).setNegativeButton("Отмена",(dialog,w)->{selecting=false;chooser=null;note("Выбор отменён");})
                .setOnCancelListener(dialog->{selecting=false;chooser=null;note("Выбор отменён");}).create();
            chooser.show();
        } catch(RuntimeException e) { note("Не удалось прочитать список Bluetooth."); }
    }
    private void begin() {
        if (!activePage() || !sessionRequested || pending || connected || selecting || permissionPending) return;
        if (!granted()) { permissionPending=true;note("Разрешите Bluetooth на Pixel");requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, PERMISSION);return; }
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
                        if(run!=generation||!activePage()||!sessionRequested){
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
        if(code==PERMISSION){permissionPending=false;if(granted()&&sessionRequested&&activePage())begin();else note("Нажмите «Подключить» после выдачи разрешения.");}
    }
    private void register(int run){
        try {
            BluetoothHidDeviceAppSdpSettings sdp=new BluetoothHidDeviceAppSdpSettings(
                "Aurora TV Remote","Local keyboard and remote","Aurora",
                (byte)(BluetoothHidDevice.SUBCLASS1_KEYBOARD|BluetoothHidDevice.SUBCLASS2_REMOTE_CONTROL),
                HidReports.DESCRIPTOR);
            registerIssued=hid.registerApp(sdp,null,null,getMainExecutor(),new BluetoothHidDevice.Callback(){
                @Override public void onAppStatusChanged(BluetoothDevice pluggedDevice,boolean active){
                    if(run!=generation||!activePage()||!sessionRequested)return;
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
                    if(run!=generation||!activePage()||!sessionRequested)return;
                    if(!device.equals(peer)){
                        if(state==BluetoothProfile.STATE_CONNECTED)stop("Подключился другой хост. Команды не отправляю.");
                        return;
                    }
                    if(state==BluetoothProfile.STATE_CONNECTED&&registered)markConnected();
                    else if(state==BluetoothProfile.STATE_DISCONNECTED&&connected)stop("ТВ отключён. Нажмите «Подключить».");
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
            });
            if(!registerIssued)stop("HID занят или недоступен. Закройте другой Bluetooth-пульт.");
        }catch(RuntimeException e){stop("Не удалось зарегистрировать пульт.");}
    }
    private void markConnected(){
        pending=false;connected=true;
        note("Пульт подключён напрямую");
        updateUi();
    }
    private void send(HidReports.Key wanted,JavaScriptReplyProxy reply,int id){
        if(!ready()||sending){respond(reply,id,false);return;}
        HidReports.Key key=bootProtocol&&wanted==HidReports.Key.OK?HidReports.Key.ENTER:wanted;
        if(bootProtocol&&key.id!=HidReports.KEYBOARD){respond(reply,id,false);return;}
        final int run=generation;
        try{
            if(!hid.sendReport(peer,key.id,key.down())){stop("Команда не передана");respond(reply,id,false);return;}
            sending=true;pressReply=reply;pressId=id;
            main.postDelayed(()->{
                if(run!=generation||hid==null||!connected)return;
                try{
                    if(!hid.sendReport(peer,key.id,key.up())){stop("Не удалось отпустить клавишу");return;}
                    sending=false;pressReply=null;respond(reply,id,true);
                }catch(RuntimeException e){stop("Связь с ТВ потеряна");}
            },65);
        }catch(RuntimeException e){stop("Связь с ТВ потеряна");respond(reply,id,false);}
    }
    private void stop(String text){
        ++generation;sessionRequested=false;
        main.removeCallbacksAndMessages(null);
        if(chooser!=null){chooser.dismiss();chooser=null;}
        BluetoothHidDevice old=hid;boolean owned=registered,issued=registerIssued;
        JavaScriptReplyProxy reply=pressReply;int id=pressId;pressReply=null;
        hid=null;pending=false;connected=false;registered=false;registerIssued=false;
        sending=false;bootProtocol=false;selecting=false;permissionPending=false;
        if(old!=null){
            try{
                if(owned&&granted()&&peer!=null&&old.getConnectionState(peer)==BluetoothProfile.STATE_CONNECTED){
                    old.sendReport(peer,1,new byte[8]);old.sendReport(peer,2,new byte[2]);old.disconnect(peer);
                }
            }catch(RuntimeException ignored){}
            if(issued)try{old.unregisterApp();}catch(RuntimeException ignored){}
            try{adapter.closeProfileProxy(BluetoothProfile.HID_DEVICE,old);}catch(RuntimeException ignored){}
        }
        if(text!=null)note(text);
        if(reply!=null)respond(reply,id,false);
    }
}
