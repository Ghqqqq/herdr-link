"""The phone-only landing page. Rows are actions, with a persistent bottom dock."""
from paint import BG,CARD,SEL,BLUE,MINT,PEACH,LILAC,INK,DIM,QUIET,RULE,TONES,TINT,HUES,MARKS,width,fit
from runtime import project,compact,clean,NAMES,LABELS,KEYS
from mobile import route
def region(c,x,y,w,h,text,act,fg,bg=BG):
    if h<=0 or w<=0:return
    caption=fit(text,w)
    c.bar(x,y,w,h,bg,act)
    c.put(x+(w-width(caption))//2,y+(h-1)//2,caption,fg,bg,True)

def dock(c,top,height,new=False):
    if new:buttons=[("‹ 取消","backhome",DIM),("O 选项目","folders",BLUE)]
    else:buttons=[("N 新建","new_mode",MINT),("O 项目","folders",BLUE),("U 账号","accounts",LILAC),("M 远控","remote",DIM)]
    for i,(label,act,color) in enumerate(buttons):
        left=1+i*(c.w-2)//len(buttons)
        right=1+(i+1)*(c.w-2)//len(buttons)
        if right-left<6:label=label.replace(" ","")
        region(c,left,top,right-left-(i!=len(buttons)-1),height,label,act,color,TINT["codex"] if act=="new_mode" else CARD)

def new_sheet(c,d):
    w,h=c.w,c.h
    top=1 if h<12 else 2
    c.put(1,0,"新建会话",INK,bold=True)
    region(c,w-10,0,9,1,"Q 取消","backhome",BLUE)
    if h>=12:c.put(1,1,fit(clean(compact(project(d.ref()))),w-2,True),DIM)
    foot=2 if h>=14 else 1
    body=h-top-foot
    if h>=13:top+=1;body-=2
    for i,(k,kind) in enumerate(KEYS.items()):
        tone=TONES[kind]; shade=TINT[kind]
        left=1+(i%2)*(w-1)//2
        wide=(w-1)//2-1
        y=top+(i//2)*(body//2)
        high=max(1,body//2-int(body>=6))
        name=NAMES.get(kind,"终端")
        if width(name)+3>wide:name=["Codex","Claude","Agy","终端"][i]
        region(c,left,y,wide,high,k.upper()+" "+name,"force:"+k,tone,shade)
    dock(c,h-foot,foot,True)

def home(c,d):
    w,h=c.w,c.h
    if d.new_mode and w>=26 and h>=7:return new_sheet(c,d)
    if w<26 or h<7:
        c.put(0,0,"会话   N 新建",MINT,n=w)
        for i,p in enumerate(d.filtered()[:min(9,max(0,h-2))]):
            c.put(0,i+1,c.number(p['pane_id'])+" "+p["desk_title"],INK,n=w)
            c.hit(0,i+1,w,1,"go:"+p["pane_id"])
        c.put(0,h-1,"0 测试 · ? 帮助",BLUE,n=w)
        return
    items=d.filtered()
    n=len(items)
    foot=2 if h>=16 else 1
    edge=h-foot
    dual=w>=78 and h>=10 and d.duo!="single" or bool(w>=55 and h>=12 and d.duo=="dual")
    left=1
    split=(w//2 if dual else w)
    wide=split-2
    route_label=route(d)
    c.put(1,0,"HERDR",MINT,bold=True)
    if w>=40:
        room=w-35 if not dual else split-11
        label=route_label if width(route_label)<=room else route_label.split()[0]
        c.put(8,0,fit(label,room),MINT if d.connection.get("route")=="direct" else DIM)
    if w>=35:
        region(c,w-26,0,8,1,"/ 搜索","find",BLUE)
    region(c,w-17,0,8,1,"0 测试","diagnose",MINT)
    region(c,w-9,0,8,1,"D 单栏" if dual else "? 帮助","duo" if dual else "help",LILAC)
    start=2 if h>=10 else 1
    if h>=10:
        prompt=(f"会话 {n}   ·   点选或按数字" if n>1 else "点会话，或按 1 继续") if n else "打开助手或终端"
        c.put(1,1,fit(prompt,wide),DIM)
    if h>=19:
        c.put(1,2,"─"*wide,RULE);start+=1
    if h>=27 and not dual and w>=35:
        from paint import panorama,style,ESC
        # The wordmark already appears in the navigation bar.
        for y,row in enumerate(panorama(wide+28,4,'dusk')):
            runs=[f"{ESC}{y+start+1};2H"];last=None
            for pair in row[28:]:
                if pair!=last:runs.append(style(*pair));last=pair
                runs.append('▀' if pair[0]!=pair[1] else ' ')
            c.lines[start+y].append(''.join(runs))
        start+=5
    bottom=edge-int(h>=10)
    room=bottom-start
    idx=next((i for i,p in enumerate(items) if p['pane_id']==d.picked),0)
    step=3 if room>=max(6,min(n,6)*3) else 2 if room>=min(max(n,1),4)*2 else 1
    if n>min(9,room//step) and room>=3:room-=1
    cap=max(1,min(9,room//step))
    d.first=max(0,min(idx,n-cap,max(d.first,idx-cap+1)))
    for ix,p in enumerate(items[d.first:d.first+cap],d.first):
        top=start+(ix-d.first)*step
        pid=p['pane_id'];key=c.number(pid)
        kind=p['kind'];state=p['state']
        tone=TONES.get(kind,BLUE)
        active=idx==ix
        bg=TINT.get(kind,SEL) if active else (CARD if ix%2==0 and step>1 else BG)
        fill=step-int(step==3 and n>1)
        c.bar(left,top,wide,fill,bg)
        c.hit(left,top,wide,step,"go:"+pid)
        row=top+int(step==3 and n==1 and h>=18)
        c.put(left+1,row," "+key+" ",BG,tone,True)
        title=p["desk_title"]
        status=LABELS[state]
        if state in ('idle','shell') and (active or n==1):status="继续"
        sl=width(status)+4 if wide>=33 else 2
        c.put(left+5,row,fit(title,wide-sl-7,True),INK,bg,True)
        if wide>=33:c.put(left+wide-sl,row,status,HUES[state] if status!="继续" else tone,bg,True)
        c.put(left+wide-2,row,"›",tone,bg,True)
        if step>=2:
            agent=NAMES.get(kind,"终端")
            detail="输入 fg 恢复" if state=="stopped" else ((agent+" · ") if title!=agent else "")+p["folder"]
            c.put(left+5,row+1,fit(detail,wide-7,True),DIM,bg)
    if not n:
        if dual:
            c.put(1,start,"还没有会话",INK,bold=True);c.put(1,start+1,"按 N 新建",MINT)
        else:
            starters(c,1,start,wide,min(3,room),d)
    end_y=start+min(n,cap)*step
    if n>cap and end_y<bottom:
        c.put(1,end_y,f"{d.first+1}–{min(n,d.first+cap)}",DIM,n=wide-18)
        if d.first:region(c,split-19,end_y,9,1,"‹ 上页","prevpage",BLUE,CARD)
        if d.first+cap<n:region(c,split-10,end_y,9,1,"下页 ›","nextpage",BLUE,CARD)
    elif bottom-end_y>=3 and n and not dual:
        c.put(1,end_y+1,"快速打开",DIM)
        starters(c,1,end_y+2,wide,min(3,bottom-end_y-2),d)
    if dual:
        rx=split+2;right=w-rx-1
        for j in range(1,edge):c.put(split,j,"│",RULE)
        y=2
        c.put(rx,y,"任务详情" if n else "快速打开",INK,bold=True);y+=1
        if n:
            p=items[idx];pid=p["pane_id"]
            c.put(rx,y,fit(p["desk_title"],right-1,True),TONES.get(p['kind'],BLUE),bold=True);y+=1
            if h>=13:
                c.put(rx,y,fit(clean(compact(project(p))),right,True),DIM);y+=1
            amount=2 if h>=13 else 1
            region(c,rx,y,right,amount,"继续会话  ›","go:"+pid,MINT,TINT["codex"]);y+=amount
            if h>=16:
                y+=1;region(c,rx,y,right//2-1,1,"R 重命名","edit:"+pid,BLUE,CARD)
                region(c,rx+right//2,y,right-right//2,1,"V 看板","toggle",LILAC,CARD);y+=1
        if edge-y>=5:
            c.put(rx,y+1,"快速打开",DIM)
            starters(c,rx,y+2,right,min(3,edge-y-2),d);y+=5
        if edge-y>=3:
            c.put(rx,y+1,fit(d.manager.summary(),right),MINT)
            c.hit(rx,y,right,3,"accounts")
    if h>=10:
        c.put(1,edge-1,fit("终端内按 Ctrl+B 再回车返回" if wide>=29 else "Ctrl+B 回车返回",wide),DIM)
    dock(c,edge,foot)

def starters(c,x,y,w,h,d):
    for i,(key,kind) in enumerate(KEYS.items()):
        left=x+w*i//4;right=x+w*(i+1)//4
        label=["C Codex","A Claude","G Agy","T 终端"][i]
        if width(label)>right-left-1:label=["Codex","Claude","Agy","终端"][i]
        region(c,left,y,right-left-int(i<3),h,label,"open:"+key,TONES[kind],TINT[kind])
