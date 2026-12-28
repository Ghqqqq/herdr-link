const {WebSocket}=require('ws');
const assert=require('node:assert').strict;
const server="127.0.0.1:19436";
const c=new WebSocket("ws://"+server+"/v1/live",{headers:{'X-Herdr-Client':'ios-v1'}})
let q=[],resolve;
c.on('message',b=>{let o=JSON.parse(b);q.push(o);if(resolve){let r=resolve;resolve=null;r()}});
c.on('error',e=>{console.error(e.message);process.exit(1)});
let nonce=0;
function send(type,fields){c.send(JSON.stringify({type,...fields}))}
async function wait(type,need=()=>true){for(;;){if(q.length){let o=q.shift();if(o.type===type&&need(o))return o;if(o.type==='error')throw Error(o.message);continue}await new Promise(r=>resolve=r)}}
(async()=>{
 const timeout=setTimeout(()=>{console.error('timeout');process.exit(1)},8200)
 const state=await wait('state')
 console.log("State",state.sessions.map(x=>[x.kind,x.state]),'accounts',state.usage.length)
 const id=state.sessions.find(x=>x.kind==='shell').id;
 send('attach',{id,cols:49,rows:17})
 await wait('attached');let begin=await wait('frame',v=>v.full);console.log('Active',begin.cols,begin.rows,begin.bytes.length);
 send('input',{id:"term_invalid",text:"x",nonce:'abc1',submit:true})
 assert.equal((await wait("error")).nonce,'abc1')
 send("key",{id,nonce:"abc2",key:"unknown"});assert.equal((await wait("error")).nonce,'abc2')
 send('input',{id,text:'\x1b[2J',nonce:'abc3',submit:true});assert.equal((await wait('error')).nonce,'abc3')
 send('input',{id,text:'苹果123',nonce:'abc4',submit:true});assert.equal((await wait("ack")).nonce,'abc4')
 let o=await wait('frame',v=>Buffer.from(v.bytes,'base64').toString().replace(/\x1b\[[0-9;?]*[A-Za-z]/g,"").includes("苹果"));console.log("UTF8 echo",o.full?"full":"incremental");
 send("input",{id,text:"duplicate",nonce:"abc4",submit:true});assert.equal((await wait("error")).nonce,"abc4")
 send('resize',{id,cols:73,rows:11});await wait('frame',f=>f.full&&f.cols===73&&f.rows===11);console.log('Resize OK')
 send('detach',{id});await wait("detached")
 send('input',{id,text:'x',nonce:'abc5',submit:true});assert.equal((await wait('error')).nonce,'abc5');
 send('attach',{id,cols:49,rows:17});await wait('attached');await wait('frame',v=>v.full);
 send('detach',{id});await wait('detached');console.log('Isolation, replay, stale targets, reconnect OK');clearTimeout(timeout);c.close()
})().catch(e=>{console.error(e);process.exit(1)})
