async page=>{
 if(page.url()!=="http://127.0.0.1:19436/")throw Error('test lab only')
 let uploads=0
 await page.routeWebSocket('ws://127.0.0.1:19436/v1/live', route=>{
   const server=route.connectToServer()
   route.onMessage(m=>{
     const o=JSON.parse(m); if(o.type==='input')uploads++
     server.send(m)
   })
   server.onMessage(async m=>{
     const o=JSON.parse(m)
     if(o.type==='ack')await page.waitForTimeout(1400)
     route.send(m)
   })
 })
 await page.reload()
 await page.getByRole('button',{name:/确认测试结果/}).tap({timeout:5000})
 const field=page.getByRole('textbox',{name:'本地草稿'})
 await field.waitFor({timeout:4000})
 await field.fill('弱网下的模拟草稿')
 if(uploads!==0)throw Error('premature dispatch')
 const action=page.getByRole('button',{name:'发送并回车'})
 await action.tap()
 await page.getByText('正在等待 Mac 确认…',{exact:true}).waitFor({timeout:1400})
 if(!(await action.isDisabled()) || (await field.inputValue())!=='弱网下的模拟草稿')throw Error('lost draft')
 await field.fill('下一段内容')
 await page.getByText('已交给 Mac',{exact:true}).waitFor({timeout:5000})
 const preserved=await field.inputValue()==='下一段内容'
 if(!preserved||uploads!==1)throw Error('stale ack cleared new draft or repeated send')
 return {local:true,uploads,preserved,ackDelayMs:1400}
}
