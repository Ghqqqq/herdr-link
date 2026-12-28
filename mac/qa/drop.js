async page=>{
 if(page.url()!=="http://127.0.0.1:19436/")throw Error('test lab only')
 let uploads=0,loss=true
 await page.routeWebSocket('ws://127.0.0.1:19436/v1/live', route=>{
   const server=route.connectToServer()
   route.onMessage(m=>{const o=JSON.parse(m);if(o.type==='input')uploads++;server.send(m)})
   server.onMessage(m=>{
     const o=JSON.parse(m)
     if(o.type==='ack'&&loss){loss=false;route.close({code:1001,reason:'synthetic disconnect'});server.close();return}
     route.send(m)
   })
 })
 await page.reload()
 const view=page.getByRole('button',{name:/确认测试结果/})
 await view.tap({timeout:5000})
 const field=page.getByRole('textbox',{name:'本地草稿'})
 await field.fill('回执丢失时保留',{timeout:4000})
 const action=page.getByRole('button',{name:'发送并回车'})
 await action.tap({timeout:4000})
 const reconnect=page.getByRole('button',{name:'重新连接',exact:true})
 await reconnect.waitFor({timeout:5000})
 if(uploads!==1||!(await action.isDisabled())||(await field.inputValue())!=='回执丢失时保留')throw Error('locked state')
 await reconnect.tap()
 await page.getByText('未收到确认，请先核对终端内容',{exact:true}).waitFor({timeout:4500})
 const preserved=(await field.inputValue())==='回执丢失时保留'
 if(!preserved||uploads!==1)throw Error('replayed')
 await action.tap()
 await page.getByText('再次发送？',{exact:true}).waitFor({timeout:3500})
 await page.getByRole('button',{name:'取消',exact:true}).tap()
 if(uploads!==1)throw Error('unexpected submit')
 return {uploads,preserved,automaticReplay:false,manualConfirmationRequired:true}
}
