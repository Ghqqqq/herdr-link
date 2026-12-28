'use strict';
(() => {
const $ = s=>document.querySelector(s), $$ = s=>[...document.querySelectorAll(s)];
const icons={
  peak:'M2 18 9 7l3.5 5L16 5l7 13H2ZM6.5 11l2.6 2 2-2M13.3 10l2.3 2L18 10',
  stack:'M4 4h16a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1ZM4 16h16M6 20h12M7 8h3',
  dots:'M5 12h.05M12 12h.05M19 12h.05',link:'M9 15 15 9m-1 8-2 2a4.95 4.95 0 0 1-7-7l2-2m3-3 2-2a4.95 4.95 0 1 1 7 7l-2 2',
  search:'M17.5 10.5a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM16 16l5 5',
  plus:'M12 5v14M5 12h14',gauge:'M3 18a10 10 0 1 1 18 0M12 14l5-5M5 13H3m18 0h-2M12 4v2M5.5 7.5 7 9M10.5 15a1.5 1.5 0 1 0 3 0 1.5 1.5 0 1 0-3 0',
  left:'M15 5 8 12l7 7',right:'M9 5l7 7-7 7',up:'m5 15 7-7 7 7',down:'m5 9 7 7 7-7',close:'M6 6l12 12M6 18 18 6',
  send:'M12 19V5M5 12l7-7 7 7',enter:'M20 5v10H4M9 10l-5 5 5 5',
  backspace:'M9 5h12v14H9l-7-7 7-7ZM12 9l6 6M12 15l6-6',
  codex:'m8 7-5 5 5 5m8-10 5 5-5 5M14 4l-4 16',
  claude:'M12 3v18M3 12h18M5.6 5.6l12.8 12.8m0-12.8L5.6 18.4M8.5 3.8l7 16.4M3.8 15.5l16.4-7',
  agy:'M12 3c.9 6 3 8.1 9 9-6 .9-8.1 3-9 9-.9-6-3-8.1-9-9 6-.9 8.1-3 9-9Zm7-1v4m-2-2h4',
  shell:'M3 4h18v16H3zM7 9l3 3-3 3m6 0h4',
  card:'M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM7 9h6M7 14h10',
  paste:'M9 5H5v16h14V5h-4M9 3h6v4H9zM8 11h8m-8 4h6',rename:'M5 16 17 4l3 3L8 19l-4 1 1-4ZM14 7l3 3',
  font:'M3 19 9 5l6 14M5 14h8m3 5 3.4-8L23 19m-5.5-3h4',pause:'M9 4h6l5 5v6l-5 5H9l-5-5V9ZM9 12h6',
  refresh:'M21 5v6h-6M3 19v-6h6M4.5 8a8 8 0 0 1 15.8 2M3.7 14a8 8 0 0 0 15.8 2'
};
function icon(name){
  const make=key=>document.createElementNS('http://www.w3.org/2000/svg',key);
  const svg=make('svg'),path=make('path');
  for(const [k,v] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':name==='dots'?3.5:1.85,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true}))svg.setAttribute(k,v);
  path.setAttribute('d',icons[name]||icons.shell);svg.append(path);return svg
}
function el(tag,cls,txt){const v=document.createElement(tag);if(cls)v.className=cls;if(txt!=null)v.textContent=txt;return v}
function btn(act,title,cls){const b=el('button',cls,title);b.type='button';b.dataset.action=act;return b}
function glyph(name,cls){const v=el('span',cls);v.append(icon(name));return v}
function badge(k){const v=glyph(kind[k]?k:'shell','appbadge');v.style.setProperty('--color',kind[k]?.[1]||'var(--sky)');return v}
$$('[data-icon]').forEach(v=>v.append(icon(v.dataset.icon)));
const kind={codex:['Codex','var(--mint)'],claude:['Claude Code','var(--amber)'],agy:['Antigravity','var(--purple)'],shell:['终端','var(--sky)']};
const statuses={blocked:['待确认','var(--amber)'],stopped:['已暂停','var(--amber)'],working:['运行中','var(--sky)'],done:['已完成','var(--mint)'],background:['后台','var(--sky)'],booting:['启动中','var(--sky)'],idle:['空闲','var(--secondary)'],unknown:['待识别','var(--secondary)'],shell:['可进入','var(--secondary)']};
let model={sessions:[],usage:[],route:'',rtt:0},socket=null,connected=false,tab='sessions',filter='all',attached=null,attempt=null;
let term=null,resizer=null,fitTimer=0,onlineTimer=0,toastTimer=0,scrollOffset=0,serial=0,active=false,idle=false;
let selected=localStorageSafe('font',13),lastTouch=null,formDirty=false,shellConfirmed=false;
const draft=$('#draft'),sheet=$('#sheet'),pending=new Map(),drafts=new Map(),uncertain=new Set();
function localStorageSafe(key,fallback){try{const n=Number(localStorage.getItem('herdr-'+key));return [11,12,13,14,15,16].includes(n)?n:fallback}catch{return fallback}}
function toast(value){const t=$('#toast');t.textContent=value;t.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.hidden=true,3200)}
function submitRaw(obj){
  if(!socket||socket.readyState!==1||!connected){toast('暂未连接，草稿已留在手机上');return false}
  if(socket.bufferedAmount>196608){toast('正在同步，请稍后再试');return false}
  socket.send(JSON.stringify(obj));return true
}
function send(obj,kind){
  const nonce='h'+Date.now().toString(36)+'_'+(++serial);
  if(!submitRaw({...obj,nonce}))return false;
  pending.set(nonce,{kind,id:obj.id,text:obj.text,time:Date.now()});return true
}
function networkLabel(){
  if(!connected)return socket?.readyState===0?'连接中':'未连接';
  const t=model.route==='relay'?'中继':model.route==='direct'?'直连':'已连接';
  return t+(model.rtt>0?' · '+Math.round(model.rtt)+' ms':'')
}
function updateNetwork(){
  $('#route span').textContent=networkLabel();
  $('#termroute').textContent=networkLabel();
  document.documentElement.style.setProperty('--signal',!connected?'#a4a8ba':model.route==='relay'?'#f8b994':'#82ebd0');
  $('#new').disabled=!connected;
  if(tab==='connection')showConnection()
}
function markLost(reason){
  connected=false;clearTimeout(onlineTimer);
  for(const p of pending.values())if(p.kind==='input')uncertain.add(p.id);
  pending.clear();updateNetwork();
  const box=$('#offline');box.replaceChildren(el('span','',reason||'连接已断开，Mac 上的任务仍会保留。'),btn('connect','重新连接'));box.hidden=false;
  if(attached||attempt){veil(reason||'网络已断开，草稿留在本机。','重新连接','connect');active=false;attempt=null;syncInput()}
}
function connect(){
  if(socket){socket.onclose=socket.onmessage=socket.onopen=null;socket.close()}
  const s=socket=new WebSocket('ws://'+location.host+'/v1/live');
  s.onmessage=e=>{
    if(s!==socket||typeof e.data!=='string')return;
    try{const v=JSON.parse(e.data);handle(v)}catch{toast('画面更新失败，请重新连接')}
  };
  s.onclose=()=>{if(s===socket)markLost('连接中断。请检查 Tailscale 和 Mac 上的 Herdr Link。')};
  s.onerror=()=>{};
  clearTimeout(onlineTimer);onlineTimer=setTimeout(()=>{if(!connected&&s===socket){s.close();markLost('等待 Mac 响应超时。')}},12000);
  updateNetwork()
}
function handle(v){
  if(v.type==='state'){
    if(attached){const fresh=v.sessions.find(x=>x.id===attached.id);if(fresh){attached=fresh;$('#title').textContent=fresh.title}}
    const changed=!connected||JSON.stringify(v.sessions)!==JSON.stringify(model.sessions);
    model=v;connected=true;clearTimeout(onlineTimer);$('#offline').hidden=true;updateNetwork();
    if(tab==='sessions'&&changed)showSessions();
    if(tab==='usage')showUsage();
    if(attached&&!active&&!attempt){
      const row=model.sessions.find(x=>x.id===attached.id);
      if(row)attach(row,true);else{goHome();toast('原会话已关闭')}
    }
    return
  }
  if(v.type==='attached'){
    if(!attempt || (attempt.id&&attempt.id!==v.id)){submitRaw({type:'detach',id:v.id});return}
    const row=model.sessions.find(x=>x.id===v.id)||{...attempt,id:v.id};
    attached=row;attempt=null;active=true;
    $('#title').textContent=row.title||kind[row.kind]?.[0]||'终端';draft.value=drafts.get(row.id)||'';
    fitDraft();syncInput();return
  }
  if(v.type==='frame'){
    if(attached?.id!==v.id||!term||!active)return;
    if(term.cols!==v.cols||term.rows!==v.rows)term.resize(v.cols,v.rows);
    if(v.full)term.reset();
    const data=Uint8Array.from(atob(v.bytes),c=>c.charCodeAt(0));
    term.write(data);$('#veil').hidden=true;
    if(v.full)scheduleFit();
    return
  }
  if(v.type==='detached'){
    if(active&&attached?.id===v.id){goHome(false);toast('会话已释放')}
    return
  }
  if(v.type==='ack'||v.type==='error'){
    const p=pending.get(v.nonce);pending.delete(v.nonce);
    if(v.type==='error'){
      if(attempt){goHome(false)}
      if(p?.kind==='input'){uncertain.add(p.id);syncInput()}
      if(!connected){socket?.close();markLost(v.message)}
      toast(v.message||'操作没有完成');return
    }
    if(p?.kind==='input'){
      if(drafts.get(p.id)===p.text){drafts.delete(p.id);if(attached?.id===p.id){draft.value='';fitDraft()}}
      uncertain.delete(p.id);syncInput();if(attached?.id===p.id)receipt('已交给 Mac','ok')
    }
    if(p?.kind==='rename'){toast('会话名称已更新');if(attached){$('#title').textContent=attached.title}}
  }
}
function group(name,items,parent){
  if(!items.length)return;
  const group=el('div','group');parent.append(el('h3','groupname',name),group);
  for(const row of items){
    const item=btn('attach','','entry'+(name==='上次使用'?' recent':''));item.dataset.id=row.id;
    const copy=el('div','entry-copy'),k=kind[row.kind]||kind.shell,st=statuses[row.state]||statuses.unknown;
    copy.append(el('strong','',row.title),el('span','sub',(row.title!==k[0]?k[0]+' · ':'')+row.folder));
    const status=el('span','status',drafts.has(row.id)?'草稿':st[0]);status.style.setProperty('--color',drafts.has(row.id)?'var(--mint)':st[1]);
    item.append(badge(row.kind),copy,status,glyph('right','arrow'));group.append(item)
  }
}
function empty(parent,title,text,action,cta){
  const div=el('div','empty');div.append(icon('stack'),el('h3','',title),el('p','',text));
  if(action)div.append(btn(action,cta));parent.append(div)
}
function showSessions(){
  const filters=$('#filters'),rows=$('#rows');filters.replaceChildren();rows.replaceChildren();rows.setAttribute('aria-busy','false');
  const q=$('#query').value.trim().toLowerCase();
  const all=model.sessions.filter(r=>!q||[r.title,r.folder,kind[r.kind]?.[0],r.kind].join(' ').toLowerCase().includes(q));
  const groups={all,attention:all.filter(r=>['blocked','stopped'].includes(r.state)),running:all.filter(r=>['working','booting','background'].includes(r.state))};
  for(const [key,label] of [['all','全部'],['attention','待处理'],['running','运行中']]){
    const b=btn('filter',label,key===filter?'selected':'');b.dataset.key=key;b.setAttribute('aria-pressed',String(key===filter));b.append(el('small','',groups[key].length));filters.append(b)
  }
  const items=groups[filter];
  if(!items.length){
    if(!model.sessions.length)empty(rows,'从一个会话开始','可以在 Mac 当前的工作区打开助手或终端。','new','新建会话');
    else if(q)empty(rows,'没有匹配的会话','试试项目名或助手名称。','cancel-search','清除搜索');
    else empty(rows,filter==='attention'?'没有待处理的任务':'暂无运行中的任务','其他会话可从全部列表进入。','show-all','显示全部');
    return
  }
  const recent=filter==='all'&&!q?(items.find(r=>r.recent)||items.find(r=>['idle','shell'].includes(r.state))):null;
  const rest=items.filter(x=>x!==recent);
  if(recent)group(recent.recent?'上次使用':'继续工作',[recent],rows);
  group(filter==='all'&&!q?(recent?'其他会话':'所有会话'):'筛选结果',rest,rows)
}
function showUsage(){
  const v=$('#usage');v.replaceChildren();
  const users=model.usage||[];
  if(!users.length)empty(v,'暂无用量数据','Mac 上的账号管理器更新缓存后，额度会显示在这里。');
  for(const o of users){
    const card=el('div','card'),line=el('div','label-line'),name=el('h3','',o.label);
    if(o.active)name.append(el('span','badgetext','当前'));
    line.append(name,el('strong','pct',o.remaining==null?'—':o.remaining+'%'));card.append(line);
    const track=el('div','meter'),bar=el('i');bar.style.width=Math.max(0,Math.min(100,o.remaining??0))+'%';track.append(bar);
    card.append(track,el('p','',o.remaining==null?'等待额度更新':'本周剩余'+(o.stale?' · 上次记录':'')));
    if(o.hour!=null)card.append(dataLine('5 小时剩余',o.hour+'%'));
    v.append(card)
  }
  v.append(el('p','dialognote','来自 Mac 上的 Codex 账号管理器。此处仅显示缓存额度，账号切换仍由 Mac 确认。'))
}
function dataLine(k,v){let row=el('div','data');row.append(el('span','',k),el('b','',v));return row}
function showConnection(){
  const v=$('#network');v.replaceChildren();const c=el('div','card');
  c.append(el('h3','',connected?'已连接 Mac':'尚未连接'),dataLine('私网','Tailscale'),dataLine('连接状态',networkLabel()),dataLine('会话数量',connected?model.sessions.length:'—'));
  const ping=btn(connected?'refresh':'connect',connected?'刷新状态':'重新连接','inline');c.append(ping);v.append(c);
  const how=el('div','card');how.append(el('h3','','添加到 iPhone 主屏幕'),el('p','','在 Safari 点分享，选择“添加到主屏幕”，打开“作为网页 App 打开”。下次接通 Tailscale 后就能点图标进入。'));v.append(how);
  const priv=el('div','card');priv.append(el('h3','','仅供已授权设备使用'),el('p','','传输由 Tailscale 加密。地址使用私网 HTTP。草稿只在本页内存中保留，关闭页面会清除。返回会话列表或断开连接，不会结束 Mac 上的任务。'));
  if(connected)priv.append(btn('disconnect','断开本页连接','inline'));v.append(priv)
}
function selectTab(name){
  tab=name;$('#heading').textContent=({sessions:'会话',usage:'Codex 用量',connection:'连接'})[name];
  $('#sessions').hidden=name!=='sessions';$('#usage').hidden=name!=='usage';$('#network').hidden=name!=='connection';
  $('#search').hidden=name!=='sessions';$('#content').scrollTop=0;
  $$('.navgroup button').forEach(v=>{v.classList.toggle('selected',v.dataset.action===name);v.setAttribute('aria-current',v.dataset.action===name?'page':'false')});
  if(name==='sessions')showSessions();else if(name==='usage')showUsage();else showConnection()
}
function modal(title){
  const body=$('#sheetbody');body.replaceChildren();$('dialog h2').textContent=title;
  if(!sheet.open)sheet.showModal();return body
}
function option(action,ic,title,description,extra){
  const b=btn(action,'','sheetline'+(extra?' '+extra:'')),copy=el('span','sheetcopy');
  copy.append(el('strong','',title));if(description)copy.append(el('small','',description));
  b.append(kind[ic]?badge(ic):icon(ic),copy,glyph('right','arrow'));return b
}
function newSession(){
  if(!connected){toast('请先连接 Mac');return}
  const body=modal('新建会话');
  const folders=new Map();for(const v of model.sessions)if(!folders.has(v.folder))folders.set(v.folder,v);
  const choice=el('label','choice');choice.append(el('span','','打开位置'));const select=el('select');select.id='where';
  const primary=el('option','','Mac 当前项目');primary.value='';select.append(primary);
  for(const [,r] of folders){const o=el('option','',r.folder+' · '+r.title);o.value=r.id;select.append(o)}
  choice.append(select);body.append(choice);
  const set=el('div','group');
  for(const [k,[name]] of Object.entries(kind)){
    const b=option('launch',k,name,k==='shell'?'打开新的终端标签':'新开独立会话');b.dataset.kind=k;set.append(b)
  }
  body.append(set,el('p','dialognote','会在 Mac 上新建标签，已有对话仍会保留。'))
}
function tools(){
  const body=modal('终端选项'),row=el('label','choice');row.append(el('span','','文字大小'));
  const scale=el('select');
  for(const n of [11,12,13,14,15,16]){const op=el('option','',n+' px');op.value=n;op.selected=selected===n;scale.append(op)}
  scale.onchange=()=>{selected=Number(scale.value);if(term)term.options.fontSize=selected;try{localStorage.setItem('herdr-font',String(selected))}catch{}scheduleFit()};
  row.append(scale);body.append(row);
  const set=el('div','group');
  for(const [act,ic,title,sub,cls] of [['paste','paste','只输入，不回车','写入当前单行草稿'],['rename','rename','重命名会话'],['clear-line','backspace','清空终端输入行','发送 Ctrl + U'],['interrupt','pause','中断当前操作','发送 Ctrl + C','danger']]){
    const b=option(act,ic,title,sub,cls);b.disabled=!active||(act==='paste'&&(!draft.value||draft.value.includes('\n')));set.append(b)
  }
  body.append(set,el('p','dialognote','在画面上上下滑动可查看输出。输入框支持换行，点发送才会提交。'))
}
function rename(){
  const body=modal('重命名会话');const i=el('input');i.id='newtitle';i.maxLength=64;i.value=attached.title;i.setAttribute('aria-label','会话名称');
  const field=el('label','field');field.append(i);body.append(field,btn('save-title','保存','cta'));i.focus();i.select()
}
function confirmSheet(text,label,action){
  const body=modal(text);body.append(el('p','dialognote',label),btn(action,'确定','cta'),btn('dismiss','取消','inline'))
}
function receipt(s,c=''){const v=$('#receipt');v.textContent=s;v.className=c}
function syncInput(){
  const locked=attached&&[...pending.values()].some(p=>p.kind==='input'&&p.id===attached.id);
  $('#send').disabled=!active||!connected||!draft.value.trim()||locked||formDirty;
  draft.disabled=!attached;
  $$('#keys button').forEach(b=>b.disabled=!active||!connected);
  if(!connected)return receipt('离线 · 草稿只留在手机上','warn');
  if(!active)return receipt('正在接回终端…');
  if(locked)return receipt('正在等待 Mac 确认…');
  if(uncertain.has(attached.id))return receipt('未收到确认，请先核对终端内容','warn');
  receipt(draft.value.length?'回车换行，点箭头发送到当前会话':'上下滑动看输出 · 文字在本地编辑')
}
function fitDraft(){draft.style.height='auto';draft.style.height=Math.max(38,draft.scrollHeight)+'px';scheduleFit()}
function sendDraft(submit=true,confirmed=false){
  if(!active||!attached||!draft.value.trim()||formDirty)return;
  if([...pending.values()].some(p=>p.kind==='input'&&p.id===attached.id))return;
  if(uncertain.has(attached.id)&&!confirmed){confirmSheet('再次发送？','上次发送未收到确认，Mac 可能已经收到。请先核对终端，避免重复执行。',submit?'again':'paste-again');return}
  const text=draft.value;
  if(new TextEncoder().encode(text).length>16384||/[\x00-\x09\x0b-\x1f\x7f]/.test(text)){toast('请去掉制表符和控制符，并保持在 16 KB 以内');return}
  if(!confirmed&&attached.kind==='shell'&&submit){
    confirmSheet('发送到终端并执行？','目标为“'+attached.title+'”。按确定会将草稿提交给此终端。','again');return
  }
  if(send({type:'input',id:attached.id,text,submit},'input')){if(submit&&confirmed)shellConfirmed=true;syncInput()}
}
function key(k,confirmed=false){
  if(k==='enter'&&attached?.kind==='shell'&&!confirmed&&!shellConfirmed){
    confirmSheet('向终端发送回车？','这会执行终端光标所在行。手机本地草稿将继续保留。','allow-enter');return
  }
  if(confirmed)shellConfirmed=true;
  if(active&&attached)send({type:'key',id:attached.id,key:k},'key')
}
function veil(msg,label,action){
  let v=$('#veil');v.replaceChildren(el('div','',msg));if(label)v.append(btn(action,label,'cta'));v.hidden=false
}
function createTerm(){
  if(!window.Terminal){toast('终端组件正在加载，请稍后再试');return false}
  if(term){term.dispose();term=null}
  const target=$('#terminal');target.replaceChildren();
  term=new window.Terminal({disableStdin:true,allowProposedApi:false,allowTransparency:false,convertEol:false,
    cursorBlink:false,scrollback:1500,fontFamily:'"SFMono-Regular",Menlo,Monaco,ui-monospace,monospace',fontSize:selected,
    lineHeight:1.14,cols:43,rows:16,theme:{background:'#101322',foreground:'#d4dcf6',cursor:'#8fe6cd',black:'#252a41',red:'#f99ab1',green:'#9de6c6',blue:'#91bafb',yellow:'#f7da9b',cyan:'#91e2e5',magenta:'#c4aff9'},linkHandler:{activate(){}},windowOptions:{}})
  // Read-only surface. No paste or link handler is bound to untrusted terminal output.
  for(const id of [8,52,1337])term.parser.registerOscHandler(id,()=>true);
  term.open(target);
  const a=target.querySelector('textarea');if(a){a.readOnly=true;a.tabIndex=-1;a.setAttribute('inputmode','none')}
  if(resizer)resizer.disconnect();resizer=new ResizeObserver(scheduleFit);resizer.observe(target);return true
}
function geometry(){
  const target=$('#terminal'),rect=target.querySelector('.xterm-screen')?.getBoundingClientRect();
  const cw=rect?.width>0?rect.width/term.cols:selected*.61;
  const ch=rect?.height>0?rect.height/term.rows:selected*1.35;
  return {cols:Math.max(24,Math.min(200,Math.floor((target.clientWidth-1)/cw))),rows:Math.max(6,Math.min(90,Math.floor((target.clientHeight-1)/ch)))}
}
let requested='';
function scheduleFit(){
  clearTimeout(fitTimer);fitTimer=setTimeout(()=>{
    if(!term||!active||!attached||$('#workspace').hidden||$('#terminal').clientHeight<20)return;
    const g=geometry(),tag=g.cols+'x'+g.rows;
    if(tag!==requested){requested=tag;submitRaw({type:'resize',id:attached.id,...g})}
  },125)
}
function attach(row,rejoin=false,launch=false){
  if(!connected||attempt)return;
  if(!window.Terminal){toast('终端正在加载，请稍后再试');return}
  attempt=row;active=false;attached=null;formDirty=false;shellConfirmed=false;scrollOffset=0;$('#tail').hidden=true;
  $('#overview').hidden=true;$('#workspace').hidden=false;
  if(!rejoin&&history.state?.herdr!=='terminal')history.pushState({herdr:'terminal'},'',location.pathname);
  $('#title').textContent=row.title;$('#termroute').textContent=networkLabel();draft.value='';fitDraft();syncInput();
  veil(launch?'正在新建会话…':'正在接回终端…');
  if(!createTerm()){goHome(false);return}
  requestAnimationFrame(()=>{
    if(attempt!==row||!term)return;const g=geometry();requested=g.cols+'x'+g.rows;term.resize(g.cols,g.rows);
    const ok=launch?send({type:'launch',kind:row.kind,ref:row.ref,...g},'launch'):submitRaw({type:'attach',id:row.id,...g});
    if(!ok)goHome(false)
  })
}
function goHome(detach=true,fromPop=false){
  if(detach&&active&&attached&&connected)submitRaw({type:'detach',id:attached.id});
  if(!fromPop&&history.state?.herdr==='terminal')history.back();
  active=false;attached=attempt=null;clearTimeout(fitTimer);resizer?.disconnect();if(term){term.dispose();term=null}
  draft.blur();draft.value='';$('#terminal').replaceChildren();$('#workspace').hidden=true;$('#overview').hidden=false;
  if(sheet.open)sheet.close();selectTab('sessions')
}
function scroll(direction,lines=4){
  if(!attached||!active)return;
  submitRaw({type:'scroll',id:attached.id,direction,lines:Math.max(1,Math.min(60,lines))});
  scrollOffset=Math.min(300,Math.max(0,scrollOffset+(direction==='up'?lines:-lines)));$('#tail').hidden=scrollOffset===0
}
for(const [k,label,symbol] of [['esc','Esc'],['tab','Tab'],['left','向左','left'],['up','向上','up'],['down','向下','down'],['right','向右','right'],['backspace','退格','backspace'],['enter','回车','enter']]){
  const b=btn('key',symbol?'':label);b.dataset.key=k;b.setAttribute('aria-label',label);if(symbol)b.append(icon(symbol));$('#keys').append(b)
}
function choose(a,b){
  switch(a){
    case 'sessions':case 'usage':case 'connection':selectTab(a);break;
    case 'connect':if(!socket||socket.readyState>1)connect();else if(connected)submitRaw({type:'refresh'});break;
    case 'disconnect':if(socket){socket.onclose=null;socket.close();socket=null}markLost('本页连接已断开。');break;
    case 'refresh':if(submitRaw({type:'refresh'}))toast('已请求更新连接状态');break;
    case 'filter':filter=b.dataset.key;showSessions();break;
    case 'show-all':filter='all';showSessions();break;
    case 'search':$('.searchrow').hidden=false;$('#query').focus();break;
    case 'cancel-search':$('#query').value='';$('.searchrow').hidden=true;filter='all';showSessions();break;
    case 'new':newSession();break;
    case 'dismiss':sheet.close();break;
    case 'launch':{
      const ref=$('#where').value;sheet.close();attach({kind:b.dataset.kind,title:kind[b.dataset.kind][0],ref},false,true);break
    }
    case 'attach':{
      const row=model.sessions.find(r=>r.id===b.dataset.id);
      if(!connected){toast('请先连接 Mac');break}
      if(row)attach(row);else toast('会话列表已变化，请重新选择');break
    }
    case 'home':goHome();break;
    case 'tools':tools();break;
    case 'send':sendDraft();break;
    case 'paste':sheet.close();sendDraft(false);break;
    case 'again':case 'paste-again':sheet.close();sendDraft(a==='again',true);break;
    case 'key':key(b.dataset.key);break;
    case 'allow-enter':sheet.close();key('enter',true);break;
    case 'clear-line':sheet.close();key('ctrl-u');break;
    case 'interrupt':confirmSheet('中断当前操作？','将向本会话发送 Ctrl + C。','ctrl-c');break;
    case 'ctrl-c':sheet.close();key('ctrl-c');break;
    case 'rename':rename();break;
    case 'save-title':{
      let name=$('#newtitle').value.trim();if(!name||!attached)return;
      if(send({type:'rename',id:attached.id,title:name},'rename')){attached.title=name;sheet.close()}break
    }
    case 'tail':for(let i=0,n=scrollOffset;i<n;i+=60)scroll('down',Math.min(60,n-i));break
  }
}
document.addEventListener('click',e=>{const b=e.target.closest('button[data-action]');if(b&&!b.disabled)choose(b.dataset.action,b)});
sheet.addEventListener('click',e=>{if(e.target===sheet&&e.clientY<sheet.getBoundingClientRect().top)sheet.close()});
$('#query').addEventListener('input',showSessions);
draft.addEventListener('input',()=>{
  if(attached){if(draft.value)drafts.set(attached.id,draft.value);else drafts.delete(attached.id)}
  fitDraft();syncInput()
});
draft.addEventListener('compositionstart',()=>{formDirty=true;syncInput()});
draft.addEventListener('compositionend',()=>{formDirty=false;syncInput()});
draft.addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.metaKey||e.ctrlKey)&&!e.isComposing){e.preventDefault();sendDraft()}});
$('#composer').addEventListener('pointerdown',e=>{if(e.target.closest('button')&&document.activeElement===draft)e.preventDefault()});
const display=$('#display');
display.addEventListener('touchstart',e=>{lastTouch=e.touches.length===1?e.touches[0].clientY:null},{passive:true});
display.addEventListener('touchmove',e=>{
  if(lastTouch==null||e.touches.length!==1)return;
  const delta=e.touches[0].clientY-lastTouch;if(Math.abs(delta)<17)return;
  const amount=Math.min(25,Math.floor(Math.abs(delta)/17));scroll(delta>0?'up':'down',amount);lastTouch=e.touches[0].clientY;e.preventDefault()
},{passive:false});
display.addEventListener('touchend',()=>{lastTouch=null});
display.addEventListener('wheel',e=>{if(e.deltaY){e.preventDefault();scroll(e.deltaY<0?'up':'down',Math.max(1,Math.min(16,Math.round(Math.abs(e.deltaY)/18))))}},{passive:false});
display.addEventListener('click',e=>{if(!e.target.closest('button')&&document.activeElement===draft)draft.blur()});
let yHandle=null;
function viewport(){
  cancelAnimationFrame(yHandle);yHandle=requestAnimationFrame(()=>{
    const v=window.visualViewport;
    if(v&&v.scale>1.01)return;
    const h=Math.floor(v?.height||innerHeight),offset=Math.max(0,Math.floor(v?.offsetTop||0));
    const root=document.documentElement;
    root.style.setProperty('--vh',h+'px');root.style.setProperty('--vtop',offset+'px');
    root.classList.toggle('keyboard',innerHeight-h>108||h<480&&document.activeElement===draft);
    scheduleFit()
  })
}
for(const v of [window,window.visualViewport].filter(Boolean)){v.addEventListener('resize',viewport);v.addEventListener('scroll',viewport)}
window.addEventListener('popstate',()=>{if(!$('#workspace').hidden)goHome(true,true)});
window.addEventListener('pagehide',()=>{if(socket)socket.close()});
document.addEventListener('visibilitychange',()=>{
  document.documentElement.classList.toggle('sleep',document.hidden);
  if(document.hidden){idle=true;return}
  if(idle&&socket&&socket.readyState>1){connect()}else if(connected)submitRaw({type:'refresh'});
  idle=false;viewport()
});
for(let i=0;i<3;i++)$('#rows').append(el('div','skeleton'));
history.replaceState({herdr:'home'},'',location.pathname);
setInterval(()=>{
  if(!connected||document.hidden)return;
  for(const v of pending.values())if(Date.now()-v.time>16000){
    if(socket)socket.close();markLost('没有收到 Mac 确认。请重连后核对终端。');break
  }
},3000);
viewport();connect();
})();
