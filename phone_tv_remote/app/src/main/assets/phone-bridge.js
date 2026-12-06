/* Android-only local transport. Original HA dashboard and controls are retained. */
(function(){
  'use strict';
  if(window.top!==window||!window.AuroraPhoneHid||window.__auroraLocalHidInstalled)return;
  window.__auroraLocalHidInstalled=true;
  const native=window.AuroraPhoneHid,tag='aurora-palace-universal-tv-v19';
  const empty=()=>({state:'disconnected',keys:[],message:'Пульт Pixel не подключён'});
  let seq=0,owner=null,epoch=0,reading=false,pending=false,state=empty(),timer=null;
  const requests=new Map(),localCards=new WeakSet();
  native.onmessage=e=>{
    try{const value=JSON.parse(e.data),item=requests.get(value.id);if(!item)return;
      requests.delete(value.id);clearTimeout(item.timer);
      if(value.ok!==true)item.reject(Error(value.message||'Bluetooth не готов'));else item.resolve(value);
    }catch{}
  };
  function request(op,key){
    return new Promise((resolve,reject)=>{
      const id=++seq,wait=setTimeout(()=>{requests.delete(id);reject(Error('Локальный Bluetooth недоступен'));},3500);
      requests.set(id,{resolve,reject,timer:wait});
      try{native.postMessage(JSON.stringify(key?{id,op,key}:{id,op}));}
      catch(e){clearTimeout(wait);requests.delete(id);reject(e);}
    });
  }
  const route=()=>['/aurora-palace-lab','/aurora-palace-lab/demo','/aurora-palace-lab/doorbell-v2','/grafinia-palace','/grafinia-palace/home'].includes(location.pathname);
  const local=c=>route()&&!document.hidden&&c?.allow===true&&c?.auroraHidAllowed===true&&
    c?.auroraHidEntity==='remote.aurora_kitchen_tv'&&c.p14Active?.()===true;
  function refresh(){if(!local(owner)){if(owner)release();return;}owner.p14Paint();}
  function release(){
    if(!owner)return;owner=null;epoch++;state=empty();pending=false;reading=false;
    if(timer){clearInterval(timer);timer=null;}request('disconnect').catch(()=>{});
  }
  async function poll(){
    if(!local(owner)){release();return;}if(reading||pending)return;
    const run=epoch;reading=true;
    try{const r=await request('status');if(run===epoch)state=r;}
    catch(e){if(run===epoch)state={...empty(),message:e.message};}
    finally{if(run===epoch){reading=false;refresh();}}
  }
  function attach(card){
    if(owner===card)return;if(owner)release();
    owner=card;localCards.add(card);epoch++;state=empty();timer=setInterval(poll,700);poll();
  }
  customElements.whenDefined(tag).then(()=>{
    const p=customElements.get(tag)?.prototype;
    if(!p||!['p14Poll','p14Paint','p14Fetch','p14State','p14Active'].every(k=>typeof p[k]==='function'))return;
    const base={poll:p.p14Poll,paint:p.p14Paint,fetch:p.p14Fetch};
    p.p14Poll=function(...args){
      if(!local(this)){if(owner===this)release();return base.poll.apply(this,args);}
      attach(this);this.p14State().last=Date.now();this.p14Paint();
    };
    p.p14Paint=function(...args){
      if(!local(this))return base.paint.apply(this,args);
      attach(this);const b=this.p14State(),actual=state.state==='connected'&&Array.isArray(state.keys);
      b.status={hid_ready:actual,ready_keys:actual?state.keys:[]};b.error='';
      base.paint.apply(this,args);
      const v=b.view;if(!v?.wrap?.isConnected)return;
      const button=v.wrap.querySelector('.tv14-row')?.children[2];
      const label=actual?'Подключено':pending||state.state==='connecting'?'Подключение…':'Подключить';
      if(v.hid.textContent!==state.message)v.hid.textContent=state.message;
      v.hid.dataset.ready=String(actual);
      for(const item of v.keys||[]){
        const ready=actual&&state.keys.includes(item.key);
        const title=item.label+(ready?' · Bluetooth Pixel':' · ожидание Pixel');
        if(item.button.title!==title)item.button.title=title;
      }
      if(!button)return;
      button.disabled=actual||pending||state.state==='connecting';
      button.title='Подключить кухонный телевизор через Bluetooth этого Pixel';
      button.setAttribute('aria-label',label);
      const text=button.querySelector('.tv14-label');if(text&&text.textContent!==label)text.textContent=label;
      const icon=button.querySelector('ha-icon');if(icon)icon.setAttribute('icon',actual?'mdi:bluetooth-connect':'mdi:bluetooth');
      button.onclick=()=>{
        if(!local(this)||owner!==this||button.disabled||pending)return;
        const run=epoch;pending=true;this.p14Paint();
        request('connect').then(r=>{if(run===epoch)state=r;}).catch(e=>{if(run===epoch)state={...empty(),message:e.message};})
          .finally(()=>{if(run===epoch){pending=false;refresh();poll();}});
      };
    };
    p.p14Fetch=async function(path,data){
      if(!local(this)){
        if(localCards.has(this)&&path==='key')throw Error('Локальный пульт закрыт');
        return base.fetch.call(this,path,data);
      }
      if(owner!==this||path!=='key'||!state.keys?.includes(data?.key)||state.state!=='connected')throw Error('Pixel не подключён');
      const run=epoch,value=await request('key',data.key);
      if(run!==epoch||owner!==this||!local(this))throw Error('Пульт закрыт');state=value;
    };
    document.addEventListener('visibilitychange',()=>{if(document.hidden)release();});
    window.addEventListener('pagehide',release);
  }).catch(()=>{});
})();
