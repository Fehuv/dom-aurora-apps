import asyncio, json, os, time, threading, re, signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dbus_next import Variant, DBusError, PropertyAccess, Message, MessageType
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method, dbus_property

ROOT='/org/aurora/hid'
SVC=ROOT+'/service0'
ADV='/org/aurora/advertisement'
UUID=lambda n: '%08x-0000-1000-8000-00805f9b34fb'%n
REPORT_MAP=bytes.fromhex('05 01 09 06 A1 01 85 01 05 07 19 E0 29 E7 15 00 25 01 75 01 95 08 81 02 95 01 75 08 81 01 95 06 75 08 15 00 25 65 05 07 19 00 29 65 81 00 C0 05 0C 09 01 A1 01 85 02 15 00 26 FF 03 19 00 2A FF 03 75 10 95 01 81 00 C0')
KEYS={'up':('keyboard',0x52),'down':('keyboard',0x51),'left':('keyboard',0x50),'right':('keyboard',0x4f),'ok':('keyboard',0x28),'back':('keyboard',0x29),'home':('consumer',0x223),'menu':('consumer',0x40),'volume_up':('consumer',0xe9),'volume_down':('consumer',0xea),'mute':('consumer',0xe2),'play_pause':('consumer',0xcd),'next':('consumer',0xb5),'previous':('consumer',0xb6)}
R=PropertyAccess.READ
class Service(ServiceInterface):
    def __init__(self,uuid=0x1812): super().__init__('org.bluez.GattService1'); self.uuid=uuid
    @dbus_property(access=R)
    def UUID(self)->'s': return UUID(self.uuid)
    @dbus_property(access=R)
    def Primary(self)->'b': return True
    @dbus_property(access=R)
    def Includes(self)->'ao': return []

class Char(ServiceInterface):
    def __init__(self,uuid,flags,value,report=False,service=SVC):
        super().__init__('org.bluez.GattCharacteristic1')
        self.uuid=uuid; self.flags=flags; self.value=value; self.report=report; self.notifying=False; self.service=service
    @dbus_property(access=R)
    def UUID(self)->'s': return UUID(self.uuid)
    @dbus_property(access=R)
    def Service(self)->'o': return self.service
    @dbus_property(access=R)
    def Flags(self)->'as': return self.flags
    @dbus_property(access=R)
    def Value(self)->'ay': return self.value
    @dbus_property(access=R)
    def Notifying(self)->'b': return self.notifying
    @method()
    def ReadValue(self,options:'a{sv}')->'ay':
        if 'read' not in self.flags and 'encrypt-read' not in self.flags: raise DBusError('org.bluez.Error.NotPermitted','read denied')
        controller.log('GATT read '+hex(self.uuid)+' peer='+str(options.get('device',Variant('o','/')).value))
        offset=options.get('offset',Variant('q',0)).value
        if offset>len(self.value): raise DBusError('org.bluez.Error.InvalidOffset','offset')
        return self.value[offset:]
    @method()
    def WriteValue(self,value:'ay',options:'a{sv}'):
        controller.log('GATT write '+hex(self.uuid)+' peer='+str(options.get('device',Variant('o','/')).value))
        if 'write-without-response' not in self.flags or len(value)!=1: raise DBusError('org.bluez.Error.NotPermitted','write denied')
        if self.uuid==0x2a4e and bytes(value) not in (b'\x00',b'\x01'): raise DBusError('org.bluez.Error.NotSupported','invalid protocol')
        self.value=bytes(value)
    @method()
    def StartNotify(self):
        if not self.report: raise DBusError('org.bluez.Error.NotSupported','not a report')
        controller.log('GATT subscribe '+hex(self.uuid)); self.notifying=True; self.emit_properties_changed({'Notifying':True})
    @method()
    def StopNotify(self):
        controller.log('GATT unsubscribe '+hex(self.uuid)); self.notifying=False; self.emit_properties_changed({'Notifying':False})
    def send(self,value):
        self.value=value
        self.emit_properties_changed({'Value':value})

class Descriptor(ServiceInterface):
    def __init__(self,path,number):
        super().__init__('org.bluez.GattDescriptor1'); self.path=path; self.number=number
    @dbus_property(access=R)
    def UUID(self)->'s': return UUID(0x2908)
    @dbus_property(access=R)
    def Characteristic(self)->'o': return self.path
    @dbus_property(access=R)
    def Flags(self)->'as': return ['read','encrypt-read']
    @method()
    def ReadValue(self,options:'a{sv}')->'ay':
        controller.log('GATT report reference read '+str(self.number))
        return bytes([self.number,1])[options.get('offset',Variant('q',0)).value:]

class Advertisement(ServiceInterface):
    def __init__(self,owner): super().__init__('org.bluez.LEAdvertisement1'); self.owner=owner
    @dbus_property(access=R)
    def Type(self)->'s': return 'peripheral'
    @dbus_property(access=R)
    def ServiceUUIDs(self)->'as': return [UUID(0x1812)]
    @dbus_property(access=R)
    def LocalName(self)->'s': return 'Aurora TV Remote'
    @dbus_property(access=R)
    def Appearance(self)->'q': return 0x03c1
    @dbus_property(access=R)
    def Discoverable(self)->'b': return True
    @dbus_property(access=R)
    def Timeout(self)->'q': return 120
    @method()
    def Release(self): self.owner.advertising=False

AGENT='/org/aurora/agent'
class Agent(ServiceInterface):
    def __init__(self, owner):
        super().__init__('org.bluez.Agent1'); self.owner=owner
    def verify(self,device):
        if not self.owner.advertising or time.monotonic()>self.owner.until or device!=self.owner.expected_path:
            raise DBusError('org.bluez.Error.Rejected','Not the selected TV or pairing window closed')
        self.owner.log('Agent authorization for selected TV')
    @method()
    def Release(self): self.owner.log('Agent released')
    @method()
    def RequestAuthorization(self,device:'o'): self.verify(device)
    @method()
    def RequestConfirmation(self,device:'o',passkey:'u'):
        self.verify(device)
        self.owner.log('Numeric comparison requires explicit confirmation')
        raise DBusError('org.bluez.Error.Rejected','Numeric comparison not supported in this test')
    @method()
    def AuthorizeService(self,device:'o',uuid:'s'):
        self.verify(device)
        if uuid.lower()!=UUID(0x1812): raise DBusError('org.bluez.Error.Rejected','Not HID')
    @method()
    def Cancel(self): self.owner.log('Pairing cancelled by BlueZ')

class Controller:
    def __init__(self):
        self.bus=None; self.registered=False; self.advertising=False; self.until=0; self.target=None; self.error=None; self.lock=asyncio.Lock(); self.objects=[]; self.reports={}; self.history=[]; self.timer=None; self.agent_registered=False; self.expected_path=None; self.pairable_before=None; self.timeout_before=None; self.previous_devices={}; self.monitor=None; self.monitor_task=None; self.monitor_events=[]; self.monitor_error=None
        try:
            with open('/data/target.json') as f: self.target=json.load(f).get('address')
        except (OSError,ValueError): pass
    def log(self,msg):
        self.history=(self.history+[{'time':time.strftime('%H:%M:%S'),'event':msg}])[-100:]
        print(msg,flush=True)
    async def connect(self):
        if self.bus: return
        p=next((p for p in ('/run/dbus/system_bus_socket','/var/run/dbus/system_bus_socket') if os.path.exists(p)),None)
        if not p: raise RuntimeError('D-Bus socket unavailable')
        self.bus=await MessageBus(bus_address='unix:path='+p).connect()
        try:
            intro=await self.bus.introspect('org.bluez','/')
            self.manager=self.bus.get_proxy_object('org.bluez','/',intro).get_interface('org.freedesktop.DBus.ObjectManager')
            objects=await self.manager.call_get_managed_objects()
            self.adapter=next(p for p,v in objects.items() if 'org.bluez.GattManager1' in v and 'org.bluez.LEAdvertisingManager1' in v)
            intro=await self.bus.introspect('org.bluez',self.adapter)
            proxy=self.bus.get_proxy_object('org.bluez',self.adapter,intro)
            self.gatt=proxy.get_interface('org.bluez.GattManager1'); self.adv=proxy.get_interface('org.bluez.LEAdvertisingManager1')
            self.props=proxy.get_interface('org.freedesktop.DBus.Properties')
            intro=await self.bus.introspect('org.bluez','/org/bluez')
            self.agent_manager=self.bus.get_proxy_object('org.bluez','/org/bluez',intro).get_interface('org.bluez.AgentManager1')
            self.bus.add_message_handler(self.event)
            await self.bus.call(Message(destination='org.freedesktop.DBus',path='/org/freedesktop/DBus',interface='org.freedesktop.DBus',member='AddMatch',signature='s',body=["type='signal',sender='org.bluez',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged'"]))
        except Exception:
            self.bus.disconnect(); self.bus=None; raise
    def event(self,msg):
        if msg.message_type==MessageType.SIGNAL and msg.interface=='org.freedesktop.DBus.Properties' and msg.member=='PropertiesChanged':
            iface,changed,_=msg.body
            if iface=='org.bluez.Device1':
                changes={k:v.value for k,v in changed.items() if k in ('Connected','Paired','Bonded','ServicesResolved')}
                if changes: self.log('Device '+str(msg.path).split('/')[-1]+': '+str(changes))
        return False
    async def monitor_start(self):
        if self.monitor and self.monitor.returncode is None: return
        self.monitor_events=[]; self.monitor_error=None
        try:
            self.monitor=await asyncio.create_subprocess_exec('btmon','-i','hci0',stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
            self.monitor_task=asyncio.create_task(self.monitor_read(self.monitor))
        except Exception as e: self.monitor_error=str(e)
    async def monitor_read(self,proc):
        patterns=('LE Connection Complete','LE Enhanced Connection Complete','Connect Complete','Disconnect Complete','Encryption Change','Encryption Key Refresh Complete','Pairing Request','Pairing Response','Pairing Failed','Authentication Complete','IO Capability Request','User Confirmation Request','LE Long Term Key Request','ATT:','L2CAP: Connection Request','L2CAP: Connection Response','L2CAP: Disconnection','Status:','Reason:','Permission denied','Operation not permitted','Failed to')
        while True:
            raw=await proc.stdout.readline()
            if not raw: break
            line=raw.decode(errors='replace').strip()
            if any(x in line for x in patterns):
                self.monitor_events=(self.monitor_events+[line[:220]])[-160:]
        await proc.wait()
        if proc.returncode and proc.returncode!=-15: self.monitor_error='btmon exit '+str(proc.returncode)
    async def monitor_stop(self):
        if self.monitor and self.monitor.returncode is None:
            self.monitor.terminate()
            try: await asyncio.wait_for(self.monitor.wait(),3)
            except asyncio.TimeoutError: self.monitor.kill(); await self.monitor.wait()
        if self.monitor_task: await self.monitor_task
        self.monitor=None; self.monitor_task=None
    async def prepare_pairing(self):
        objects=await self.manager.call_get_managed_objects()
        matches=[p for p,v in objects.items() if 'org.bluez.Device1' in v and v['org.bluez.Device1'].get('Address',Variant('s','')).value.upper()=='60:3D:61:79:4B:95']
        if len(matches)>1: raise RuntimeError('Ambiguous TV-Station')
        self.expected_path=matches[0] if matches else self.adapter+'/dev_60_3D_61_79_4B_95'
        self.bus.export(AGENT,Agent(self))
        try:
            await self.agent_manager.call_register_agent(AGENT,'NoInputNoOutput')
            self.agent_registered=True
            # Do not replace the system default agent; this agent handles our own pairing requests.
            self.pairable_before=(await self.props.call_get('org.bluez.Adapter1','Pairable')).value
            self.log('Adapter Pairable='+str(self.pairable_before))
            if not self.pairable_before:
                self.timeout_before=(await self.props.call_get('org.bluez.Adapter1','PairableTimeout')).value
                await self.props.call_set('org.bluez.Adapter1','PairableTimeout',Variant('u',120))
                await self.props.call_set('org.bluez.Adapter1','Pairable',Variant('b',True))
                self.log('Pairable enabled for 120 seconds (BlueZ timeout)')
            else:
                self.log('Pairable already enabled; preserving existing settings')
        except Exception:
            await self.cleanup_agent()
            raise
    async def cleanup_agent(self):
        if self.bus and self.timeout_before is not None:
            try:
                await self.props.call_set('org.bluez.Adapter1','Pairable',Variant('b',False))
                await self.props.call_set('org.bluez.Adapter1','PairableTimeout',Variant('u',self.timeout_before))
                self.timeout_before=None
                self.log('Original Pairable settings restored')
            except Exception as e: self.log('Pairable restore failed: '+str(e))
        if self.bus and self.agent_registered:
            try: await self.agent_manager.call_unregister_agent(AGENT)
            except Exception as e: self.log('Agent cleanup: '+str(e))
        self.agent_registered=False
        if self.bus: self.bus.unexport(AGENT)
    async def devices(self):
        objects=await self.manager.call_get_managed_objects()
        result=[]
        for p,v in objects.items():
            if not p.startswith(self.adapter+'/') or 'org.bluez.Device1' not in v: continue
            d=v['org.bluez.Device1']; get=lambda k,default=None:d[k].value if k in d else default
            if get('Connected') or get('Paired'):
                result.append({'name':get('Alias',''),'address':get('Address'),'connected':get('Connected',False),'paired':get('Paired',False),'bonded':get('Bonded'),'resolved':get('ServicesResolved'),'address_type':get('AddressType'),'uuids':get('UUIDs',[])})
        return result
    def export(self,p,obj):
        self.bus.export(p,obj); self.objects.append((p,obj))
    async def register(self):
        if self.registered: return
        await self.connect()
        self.export(SVC,Service())
        chars=[(0x2a4a,['read','encrypt-read'],bytes.fromhex('11010002'),None),(0x2a4b,['read','encrypt-read'],REPORT_MAP,None),(0x2a4d,['read','encrypt-read','notify'],bytes(8),'keyboard'),(0x2a4d,['read','encrypt-read','notify'],bytes(2),'consumer'),(0x2a4e,['read','encrypt-read','write-without-response','encrypt-write'],b'\x01',None),(0x2a4c,['write-without-response','encrypt-write'],b'\x00',None)]
        for i,(u,flags,val,kind) in enumerate(chars):
            p=SVC+'/char'+str(i); c=Char(u,flags,val,kind is not None); self.export(p,c)
            if kind:
                self.reports[kind]=c; self.export(p+'/desc0',Descriptor(p,1 if kind=='keyboard' else 2))
        for path,uuid,chars2 in [(ROOT+'/service1',0x180f,[(0x2a19,bytes([100]))]),(ROOT+'/service2',0x180a,[(0x2a29,b'DOM Aurora'),(0x2a24,b'Aurora TV Remote')])]:
            self.export(path,Service(uuid))
            for i,(u,val) in enumerate(chars2): self.export(path+'/char'+str(i),Char(u,['read'],val,False,path))
        self.boot=Char(0x2a22,['read','encrypt-read','notify'],bytes(8),True)
        self.export(SVC+'/bootin',self.boot)
        self.export(SVC+'/bootout',Char(0x2a32,['read','encrypt-read','write-without-response','encrypt-write'],bytes(1)))
        try:
            await asyncio.wait_for(self.gatt.call_register_application(ROOT,{}),10)
            self.registered=True; self.log('GATT HID registered')
        except Exception:
            await self.stop(); raise
    async def stop_ad(self):
        if self.advertising:
            try: await asyncio.wait_for(self.adv.call_unregister_advertisement(ADV),5)
            except Exception as exc: self.log('Unregister advertisement: '+str(exc))
        self.advertising=False; self.until=0
        if self.bus: self.bus.unexport(ADV)
        await self.cleanup_agent()
        await self.monitor_stop()
    async def expire(self):
        await asyncio.sleep(120)
        async with self.lock: await self.stop_ad(); self.log('Pairing window closed')
    async def stop(self):
        if self.timer and self.timer is not asyncio.current_task(): self.timer.cancel()
        self.timer=None
        await self.stop_ad()
        if self.bus:
            if self.registered:
                try: await asyncio.wait_for(self.gatt.call_unregister_application(ROOT),5)
                except Exception: pass
            for p,obj in reversed(self.objects): self.bus.unexport(p,obj)
            self.bus.disconnect()
        self.bus=None; self.objects=[]; self.registered=False; self.reports={}; self.pairable_before=None
    async def status(self):
        await self.connect()
        dev=await self.devices()
        return {'ok':True,'version':'0.2.4','pairable':(await self.props.call_get('org.bluez.Adapter1','Pairable')).value,'agent_registered':self.agent_registered,'registered':self.registered,'advertising':self.advertising,'seconds':max(0,int(self.until-time.monotonic())) if self.advertising else 0,'target':self.target,'devices':dev,'subscribed':{k:c.notifying for k,c in self.reports.items()},'last_error':self.error,'history':self.history,'monitor_running':bool(self.monitor and self.monitor.returncode is None),'monitor_error':self.monitor_error,'monitor_events':self.monitor_events}
    async def action(self,action,data):
        async with self.lock:
            try:
                if action=='register': await self.register()
                elif action=='pair':
                    await self.register()
                    if self.timer: self.timer.cancel()
                    await self.stop_ad()
                    await self.monitor_start()
                    try: await self.prepare_pairing()
                    except Exception:
                        await self.monitor_stop(); raise
                    await asyncio.sleep(.5)
                    self.bus.export(ADV,Advertisement(self))
                    try: await asyncio.wait_for(self.adv.call_register_advertisement(ADV,{}),10)
                    except Exception:
                        await self.stop_ad(); raise
                    self.advertising=True; self.until=time.monotonic()+120; self.timer=asyncio.create_task(self.expire()); self.log('120-second advertising window opened')
                elif action=='forget_tv':
                    if data.get('address')!='60:3D:61:79:4B:95': raise ValueError('Only confirmed TV address allowed')
                    await self.stop()
                    await self.connect()
                    objects=await self.manager.call_get_managed_objects()
                    matches=[p for p,v in objects.items() if p.startswith(self.adapter+'/') and 'org.bluez.Device1' in v and v['org.bluez.Device1'].get('Address',Variant('s','')).value.upper()=='60:3D:61:79:4B:95']
                    if len(matches)!=1: raise RuntimeError('Expected one known TV')
                    d=objects[matches[0]]['org.bluez.Device1']
                    if d.get('Connected',Variant('b',False)).value: raise RuntimeError('TV still connected')
                    if d.get('Alias',Variant('s','')).value!='TV-Station': raise RuntimeError('TV identity mismatch')
                    intro=await self.bus.introspect('org.bluez',self.adapter)
                    adapter=self.bus.get_proxy_object('org.bluez',self.adapter,intro).get_interface('org.bluez.Adapter1')
                    await adapter.call_remove_device(matches[0])
                    self.target=None
                    if os.path.exists('/data/target.json'): os.unlink('/data/target.json')
                    self.log('Removed only confirmed TV-Station bond')
                elif action=='stop': await self.stop()
                elif action=='target':
                    await self.connect()
                    addr=str(data.get('address','')).upper()
                    if not re.fullmatch('[0-9A-F]{2}(:[0-9A-F]{2}){5}',addr): raise ValueError('Invalid address')
                    if addr!='60:3D:61:79:4B:95' or not any(d['address']==addr and d['paired'] for d in await self.devices()): raise ValueError('Choose the known paired TV')
                    self.target=addr
                    with open('/data/target.tmp','w') as f: json.dump({'address':addr},f)
                    os.replace('/data/target.tmp','/data/target.json'); self.log('Target selected')
                elif action=='key':
                    key=data.get('key'); kind,val=KEYS[key]
                    if not self.registered or not self.target: raise RuntimeError('Register HID and select paired TV first')
                    connected=[d for d in await self.devices() if d['connected']]
                    if len(connected)!=1 or connected[0]['address']!=self.target or not connected[0]['paired']: raise RuntimeError('Only the selected paired TV may be connected; command blocked')
                    c=self.reports[kind]
                    if kind=='keyboard' and not c.notifying and self.boot.notifying: c=self.boot
                    if not c.notifying: raise RuntimeError('TV has not subscribed to this HID report')
                    pressed=bytes([0,0,val,0,0,0,0,0]) if kind=='keyboard' else val.to_bytes(2,'little')
                    try:
                        c.send(pressed); await asyncio.sleep(.09)
                    finally: c.send(bytes(len(pressed)))
                    self.log('HID report emitted: '+key)
                else: raise ValueError('Unknown action')
                self.error=None
                return await self.status()
            except Exception as exc:
                self.error=str(exc); self.log('Error: '+self.error)
                return {'ok':False,'error':self.error,'registered':self.registered,'advertising':self.advertising}

PAGE='''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Aurora TV Remote</title><style>body{background:#142c29;color:#fae5be;font:16px system-ui;padding:14px}main{max-width:530px;margin:auto;padding:16px;border:1px solid #b99657;border-radius:20px;background:#203a36}button,select{font:inherit;background:#edcf96;color:#49311b;border:1px solid #b99657;border-radius:12px;padding:12px;margin:3px;min-height:44px}button:disabled{opacity:.4}.pad{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;max-width:260px;margin:auto}.row{display:flex;flex-wrap:wrap;justify-content:center}pre{font-size:11px;white-space:pre-wrap;overflow-wrap:anywhere}small{display:block}#msg{min-height:30px}</style><main><h2>DOM Aurora · TV Remote</h2><small>0.2.4 · экспериментальный BLE HID</small><p id="state">Загрузка…</p><div class="row"><button onclick="act('register')">Проверить HID</button><button onclick="act('pair')">Сопряжение · 120 с</button><button onclick="act('stop')">Остановить HID</button></div><p>На ТВ: настройки Bluetooth → добавить устройство → Aurora TV Remote. Затем выберите именно телевизор ниже.</p><select id="tv"><option value="">Подключённые устройства</option></select><button onclick="act('target',{address:document.querySelector('#tv').value})">Выбрать ТВ</button><div class="pad"><span></span><button data-key="up">▲</button><span></span><button data-key="left">◀</button><button data-key="ok">OK</button><button data-key="right">▶</button><span></span><button data-key="down">▼</button><span></span></div><div class="row"><button data-key="back">Назад</button><button data-key="home">Домой</button><button data-key="menu">Меню</button><button data-key="volume_down">−</button><button data-key="mute">Тихо</button><button data-key="volume_up">+</button><button data-key="previous">⏮</button><button data-key="play_pause">⏯</button><button data-key="next">⏭</button></div><p id="msg"></p><details><summary>Диагностика и журнал</summary><pre id="raw"></pre></details></main><script>
const q=s=>document.querySelector(s);
let busy=false;
function show(s){q('#state').textContent=(s.registered?'HID зарегистрирован':'HID выключен')+(s.advertising?' · поиск '+s.seconds+' с':'')+(s.target?' · ТВ выбран':'');q('#raw').textContent=JSON.stringify(s,null,2);let old=q('#tv').value;if(document.activeElement!==q('#tv')){q('#tv').replaceChildren(new Option('Выберите ТВ',''));for(const d of s.devices||[])if(d.paired)q('#tv').add(new Option(d.name+' · '+d.address,d.address));q('#tv').value=old||s.target||'';}for(const b of document.querySelectorAll('[data-key]'))b.disabled=!(s.registered&&s.target&&s.devices?.filter(d=>d.connected).length===1&&s.devices.some(d=>d.connected&&d.paired&&d.address===s.target)&&(b.dataset.key.match(/^(up|down|left|right|ok|back)$/)?s.subscribed?.keyboard:s.subscribed?.consumer));}
async function refresh(){if(busy)return;try{show(await(await fetch('api/status',{cache:'no-store'})).json())}catch(e){q('#msg').textContent=e.message}}
async function act(a,d={}){if(busy)return;busy=true;try{const s=await(await fetch('api/'+a,{method:'POST',headers:{'Content-Type':'application/json','X-Aurora-Action':'1'},body:JSON.stringify(d)})).json();q('#msg').textContent=s.ok?'Команда обработана; проверьте ТВ':s.error;show(s)}catch(e){q('#msg').textContent=e.message}finally{busy=false;refresh()}}
for(const b of document.querySelectorAll('[data-key]'))b.onclick=()=>act('key',{key:b.dataset.key});refresh();setInterval(refresh,2500);
</script></html>'''

class HTTP(BaseHTTPRequestHandler):
    def reply(self,result,status=200):
        raw=json.dumps(result,ensure_ascii=False).encode()
        self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(raw)
    def run(self,coro):
        return asyncio.run_coroutine_threadsafe(coro,loop).result(timeout=35)
    def do_GET(self):
        path=self.path.split('?')[0]
        if path=='/':
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers();self.wfile.write(PAGE.encode());return
        if path!='/api/status': self.send_error(404);return
        try: self.reply(self.run(controller.status()))
        except Exception as e: self.reply({'ok':False,'error':str(e)},503)
    def do_POST(self):
        if not self.path.startswith('/api/') or self.headers.get('X-Aurora-Action')!='1' or self.headers.get('Content-Type','').split(';')[0]!='application/json':
            self.send_error(403);return
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=1024: raise ValueError('Invalid request size')
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict): raise ValueError('Invalid body')
            result=self.run(controller.action(self.path[5:],data)); self.reply(result,200 if result.get('ok') else 409)
        except Exception as e: self.reply({'ok':False,'error':str(e)},400)

async def main():
    global loop,controller
    loop=asyncio.get_running_loop();controller=Controller()
    http=ThreadingHTTPServer(('0.0.0.0',8099),HTTP)
    threading.Thread(target=http.serve_forever,daemon=True).start()
    print('Aurora 0.2.4 started; HID inactive',flush=True)
    done=asyncio.Event()
    for sig in (signal.SIGTERM,signal.SIGINT): loop.add_signal_handler(sig,done.set)
    try: await done.wait()
    finally:
        async with controller.lock: await controller.stop()

if __name__=='__main__': asyncio.run(main())
