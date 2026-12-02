import asyncio, json, os, html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dbus_next.aio import MessageBus

async def probe():
    bus = None
    try:
        socket = next((p for p in ('/run/dbus/system_bus_socket','/var/run/dbus/system_bus_socket') if os.path.exists(p)), None)
        if not socket:
            return {'ok':False,'error':'Host D-Bus socket not found'}
        bus = await MessageBus(bus_address='unix:path='+socket).connect()
        introspection = await bus.introspect('org.bluez','/')
        manager = bus.get_proxy_object('org.bluez','/',introspection).get_interface('org.freedesktop.DBus.ObjectManager')
        objects = await manager.call_get_managed_objects()
        adapters=[]
        for path, interfaces in objects.items():
            if 'org.bluez.Adapter1' not in interfaces:
                continue
            props=interfaces['org.bluez.Adapter1']
            adv=interfaces.get('org.bluez.LEAdvertisingManager1',{})
            def get(p,k):
                return p[k].value if k in p else None
            adapters.append({'adapter':path,'powered':get(props,'Powered'),'roles':get(props,'Roles'),'discovering':get(props,'Discovering'),'gatt_manager':'org.bluez.GattManager1' in interfaces,'advertising_manager':'org.bluez.LEAdvertisingManager1' in interfaces,'advertising_supported':get(adv,'SupportedInstances'),'advertising_active':get(adv,'ActiveInstances')})
        return {'ok':bool(adapters),'adapters':adapters,'mode':'read-only','hid_registered':False}
    except Exception as exc:
        return {'ok':False,'error':str(exc),'mode':'read-only'}
    finally:
        if bus is not None: bus.disconnect()

def run_probe():
    try: return asyncio.run(asyncio.wait_for(probe(), 12))
    except Exception as exc: return {'ok':False,'error':type(exc).__name__}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split('?')[0] not in ('/','/api/status'):
            self.send_error(404); return
        result=run_probe()
        raw=json.dumps(result,ensure_ascii=False,indent=2)
        if self.path.split('?')[0]=='/api/status':
            data=raw.encode(); typ='application/json'
        else:
            data=('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>DOM Aurora Bluetooth</title><style>body{background:#142b2b;color:#f5e4bf;font:16px system-ui;padding:24px}main{max-width:700px;margin:auto;border:1px solid #c9a66b;border-radius:20px;padding:20px;background:#203c39}pre{white-space:pre-wrap;overflow-wrap:anywhere}button{background:#e4c58a;border:0;border-radius:10px;padding:12px}</style><main><h1>DOM Aurora · Bluetooth</h1><p>Диагностика без изменения адаптера. HID пока не зарегистрирован.</p><pre>'+html.escape(raw)+'</pre><button onclick="location.reload()">Повторить проверку</button></main></html>').encode();typ='text/html; charset=utf-8'
        self.send_response(200);self.send_header('Content-Type',typ);self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(data)

if __name__=='__main__':
    print(json.dumps(run_probe(),ensure_ascii=False),flush=True)
    ThreadingHTTPServer(('0.0.0.0',8099),Handler).serve_forever()
