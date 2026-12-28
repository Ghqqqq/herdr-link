const {WebSocket}=require('ws'),assert=require('assert/strict')
const w=new WebSocket('ws://127.0.0.1:19436/v1/live',{headers:{'X-Herdr-Client':'ios-v1'}})
let pending=[],next=null;
w.on('message',b=>{let m=JSON.parse(b);pending.push(m);if(next){next();next=null}})
function send(m){w.send(JSON.stringify(m))}
async function wait(type){while(true){if(pending.length){let q=pending.shift();if(q.type===type)return q;if(q.type.endsWith('error'))throw new Error(q.message)}else await new Promise(x=>next=x)}}
const timer=setTimeout(()=>{console.error('timeout');process.exit(1)},6800)
;(async()=>{
const sessions=(await wait('state')).sessions,id=sessions.find(x=>x.kind==='shell').id
send({type:'attach',id,rows:21,cols:50})
await wait('attached');await wait('frame')
send({type:'history',id,lines:120})
let data=await wait('history')
console.log('First page:',data.historyCount,data.historyMore,'URL:',data.urls[0],'oldest',data.history[0]?.slice(0,20))
assert.equal(data.historyCount,120);assert.equal(data.historyMore,true)
assert(data.urls[0].includes('19437'))
send({type:'history',id,lines:512});data=await wait('history');console.log('Expanded:',data.historyCount,data.historyMore,data.history[0]?.slice(0,23))
assert(data.historyCount>200)
send({type:'preview.open',origin:'http://localhost:19437',nonce:'q2',allowWrites:false})
let info=await wait('preview.ready')
let url='http://127.0.0.1:'+info.previewPort
let e=await fetch(url+'/demo');assert.equal(e.status,403)
let ok=await fetch(url+'/demo?mode=duo',{headers:{cookie:'HerdrPreviewGate='+info.ticket}})
assert.equal(ok.status,200);assert((await ok.text()).includes('暮色工作室'))
send({type:'preview.close',nonce:'q2'});send({type:'detach',id});await wait('detached')
try{let res=await fetch(url);assert.fail('lease open '+res.status)}catch(e){if(e.code==='ERR_ASSERTION')throw e}
console.log('History, guard, HTML preview & cleanup verified');w.close();clearTimeout(timer)
})().catch(e=>{console.error(e);process.exit(1)})
