const {test}=require('node:test');
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../app/src/main/assets/phone-bridge.js'),'utf8');
const flush=()=>new Promise(r=>setImmediate(r));
function fixture(withBridge=true){
  const messages=[],timers=new Map(),events={};let counter=0,serverPoll=0,serverKeys=0;
  let actual={state:'disconnected',keys:[],message:'Пульт Pixel не подключён'};
  const native={postMessage(raw){
    const req=JSON.parse(raw);messages.push(req);
    if(req.op==='connect')actual={state:'connected',keys:['up','ok','volume_up'],message:'Пульт подключён напрямую'};
    if(req.op==='disconnect')actual={state:'disconnected',keys:[],message:'Пульт закрыт'};
    Promise.resolve().then(()=>native.onmessage({data:JSON.stringify({id:req.id,ok:true,...actual})}));
  }};
  const loc={pathname:'/aurora-palace-lab/demo'},doc={hidden:false,addEventListener:(k,f)=>events[k]=f};
  const label={textContent:''},icon={setAttribute(){}};
  const button={disabled:false,setAttribute(){},querySelector(s){return s==='ha-icon'?icon:label}};
  const view={wrap:{isConnected:true,querySelector(){return {children:[null,null,button]}}},hid:{textContent:'',dataset:{}},keys:[{key:'up',label:'Вверх',button:{title:''}}]};
  class Existing{
    constructor(){this.allow=true;this.auroraHidAllowed=true;this.auroraHidEntity='remote.aurora_kitchen_tv';this.active=true;this.s={view};}
    p14Active(){return this.active;}p14State(){return this.s;}p14Poll(){serverPoll++;}
    p14Paint(){for(const k of view.keys)k.button.disabled=!this.s.status?.ready_keys?.includes(k.key);}
    async p14Fetch(){serverKeys++;}
  }
  const w={addEventListener:(k,f)=>events[k]=f};w.top=w;if(withBridge)w.AuroraPhoneHid=native;
  vm.runInNewContext(source,{window:w,document:doc,location:loc,customElements:{whenDefined:()=>Promise.resolve(),get:()=>Existing},setInterval:f=>{timers.set(++counter,f);return counter;},clearInterval:id=>timers.delete(id),setTimeout,clearTimeout,Date,JSON,Error});
  return {Existing,button,label,view,messages,doc,loc,timers,events,stats:()=>({serverPoll,serverKeys})};
}
test('without native bridge original HA remains unchanged',async()=>{
  const f=fixture(false);await flush();const c=new f.Existing();c.p14Poll();await c.p14Fetch('key',{key:'up'});
  assert.deepEqual(f.stats(),{serverPoll:1,serverKeys:1});assert.equal(f.messages.length,0);
});
test('existing button connects, and keys go only to Pixel',async()=>{
  const f=fixture();await flush();const c=new f.Existing();c.p14Poll();await flush();
  assert.equal(f.label.textContent,'Подключить');assert.equal(f.messages.filter(x=>x.op==='connect').length,0);
  f.button.onclick();await flush();await flush();assert.equal(f.label.textContent,'Подключено');
  assert.equal(f.view.keys[0].button.disabled,false);await c.p14Fetch('key',{key:'up'});
  assert.equal(f.messages.filter(x=>x.op==='key').length,1);assert.equal(f.stats().serverKeys,0);
  await assert.rejects(c.p14Fetch('key',{key:'power'}));c.active=false;
  for(const tick of [...f.timers.values()])await tick();await flush();
  assert.equal(f.messages.filter(x=>x.op==='disconnect').length,1);
  await assert.rejects(c.p14Fetch('key',{key:'up'}));assert.equal(f.stats().serverKeys,0);
});
test('other rooms and routes keep the original behavior',async()=>{
  const f=fixture();await flush();const c=new f.Existing();c.active=false;c.p14Poll();await c.p14Fetch('key',{key:'up'});
  assert.deepEqual(f.stats(),{serverPoll:1,serverKeys:1});assert.equal(f.messages.length,0);
});
