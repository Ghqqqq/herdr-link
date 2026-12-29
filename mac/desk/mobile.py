"""Phone layout. Keep the launcher, live sessions and quota navigation usable over SSH."""
from paint import (BG, CARD, SEL, INK, DIM, QUIET, BLUE, MINT, PEACH, LILAC, GOLD,
                   TONES, TINT, HUES, MARKS, width, fit, RULE)
from runtime import compact, clean, project, KEYS, NAMES, LABELS
from accounts import Accounts, tag, number, weekly_only, pct, reset_text, windows
from remote import Remote, DESCR, command, wrap, link_label

def text(c,y,s,fg=DIM,bg=BG):
    if 0<=y<c.h:c.put(1,y,fit(s,c.w-2),fg,bg)
def end(c,y,s,key,color=BLUE):
    c.button(c.w-width(s)-1,y,s,key,color,CARD)
def title(c,s,editing=False):
    text(c,0,s,INK);end(c,0," ‹ 返回 " if editing else " ‹ Q 返回 ","esc")
def buttons(c,y,menu):
    room=c.w-2
    for i,(label,k,tone) in enumerate(menu):
        x=1+i*room//len(menu);n=(i+1)*room//len(menu)-i*room//len(menu)-1
        c.bar(x,y,n,1,CARD,k)
        val=fit(label,n)
        c.put(x+(n-width(val))//2,y,val,tone,CARD,True)
def route(d):
    info=d.connection
    if not info.get("attached"):return "本机"
    name={"direct":"直连","relay":"中继"}.get(info.get("route"),"在线")
    ms=info.get("rtt",0)
    return (name+" "+str(ms)+"ms") if isinstance(ms,int) and ms>0 else name

def mobile_size(c,d):
    info=d.connection
    full=info.get("cols") or c.w
    lines=info.get("rows") or c.h
    return bool(info.get("attached") and 0<=full-c.w<=39 and -2<=lines-c.h<=6)

def splitpoint(c,d):
    # Fold position is estimated from the remote PTY, after subtracting Herdr's native sidebar.
    if c.w<54 or c.h<9 or d.duo=="single" or d.listing():return None
    if d.duo=="dual":
        if mobile_size(c,d):
            reflect=c.w-(d.connection.get("cols") or c.w)//2
            if reflect>=18 and c.w-reflect>=23:return reflect
        return c.w//2
    if not mobile_size(c,d) and c.h>=23:return None
    full=d.connection.get("cols",0) if mobile_size(c,d) else c.w
    if full<78:return None
    cut=c.w-full//2
    if cut<18 or c.w-cut<24:return None
    return cut

def phone_layout(c,d):
    if getattr(d,"independent",False) and d.duo!="board":return True
    if d.duo in ("single","dual"):return True
    if d.mode=="list" or d.duo=="board":return c.w<46 or c.h<18
    return c.w<64 or c.h<18 or mobile_size(c,d) or (c.h<=22 and c.w>=75)

def duo_controls(c,d,cut):
    c.put(1,0,"HERDR",LILAC,bold=True)
    c.put(8,0,fit(clean(compact(project(d.ref()))),cut-10,True),DIM)
    c.put(cut+2,0,route(d),MINT,bold=True,n=c.w-cut-22 if c.w-cut>=36 else c.w-cut-13)
    end(c,0," D 单栏 ","duo",BLUE)
    if c.w-cut>=36:c.button(c.w-19,0," 0 测试 ","diagnose",MINT,CARD)
    depth=2 if c.h>=11 else 1
    for i,(k,kind) in enumerate(KEYS.items()):
        lo,hi=(1,cut-1) if i<2 else (cut+2,c.w-1)
        n=(hi-lo-1)//2
        x=lo if i%2==0 else lo+n+1
        width_i=n if i%2==0 else hi-x
        label=k.upper()+" "+NAMES.get(kind,"终端")
        if width(label)>width_i:label=("C Codex","A Claude","G Agy","T 终端")[i]
        if width(label)>width_i:label=("C","A","G","T")[i]
        tone=TONES[kind];bg=TINT[kind]
        c.bar(x,1,width_i,depth,bg,"open:"+k)
        c.put(x+max(0,(width_i-width(label))//2),1,fit(label,width_i),tone,bg,True)
        if depth>1:
            st="切回" if kind and d.in_project(kind) else "新建"
            c.put(x+max(0,(width_i-width(st))//2),2,st,INK,bg)
            if kind and width_i>=11:c.button(x+width_i-2,2," +","force:"+k,tone,bg)
    return 1+depth

def duo(c,d,cut):
    w,h=c.w,c.h
    for y in range(h):c.put(cut,y,"│",RULE)
    y=duo_controls(c,d,cut)
    if h>=18:y+=1
    left=1;lw=cut-2;rx=cut+2;rw=w-rx-1
    items=d.filtered();n=len(items)
    c.put(left,y,"会话 "+str(n),INK,bold=True)
    c.button(cut-9,y," / 搜索 ","find",BLUE,SEL)
    c.put(rx,y,"任务详情" if n else "项目概览",INK,bold=True)
    if rw>32 and w>=66 and h>=18:c.button(w-12,y," V 看板 ","toggle",BLUE,CARD)
    y+=1
    if h>=17:
        c.put(left,y,"─"*lw,RULE);c.put(rx,y,"─"*rw,RULE);y+=1
    rh=2 if h>=14 else 1
    bottom=h-2 if h>=20 else h-1
    cap=max(1,(bottom-y)//rh)
    idx=next((i for i,p in enumerate(items) if p["pane_id"]==d.picked),0)
    d.first=max(0,min(idx,n-cap,max(d.first,idx-cap+1)))
    if not items:
        c.put(left,y,"按字母启动助手",DIM,n=lw-1)
    for i,p in enumerate(items[d.first:d.first+cap],d.first):
        py=y+(i-d.first)*rh;pid=p["pane_id"]
        sel=idx==i;bg=SEL if sel else BG
        color=TONES.get(p["kind"],BLUE);st=p["state"]
        c.bar(left,py,lw,rh,bg,"pickrow:"+pid if not sel else "go:"+pid)
        c.put(left+1,py,c.number(pid),color,bg,True)
        c.put(left+4,py,fit(p["desk_title"],lw-8,True),INK,bg,sel)
        c.put(left+lw-2,py,MARKS[st],HUES[st],bg)
        if rh==2:c.put(left+4,py+1,fit(LABELS[st]+" · "+p['folder'],lw-5),HUES[st],bg)
    if n:
        item=items[idx];pid=item["pane_id"];st=item["state"]
        accent=TONES.get(item['kind'],BLUE)
        c.put(rx,y,fit(NAMES.get(item["kind"],"终端"),rw-10),accent,bold=True)
        state=LABELS[st]
        c.put(rx+rw-width(state)-1,y,state,HUES[st])
        label=item["desk_title"]
        if label==NAMES.get(item["kind"],"终端"):label=item["folder"]
        c.put(rx,y+1,fit(label,rw,True),INK,bold=True)
        r=y+2
        if r<bottom-1:
            c.put(rx,r,fit(clean(compact(project(item))),rw,True),DIM);r+=1
        detail={"stopped":"在原终端输入 fg 恢复","blocked":"等待确认或答复","done":"本轮已结束","working":"助手正在工作","shell":"可切回此终端","idle":"等待新指令"}.get(st,"")
        if r<bottom-2 and detail:c.put(rx,r,fit(detail,rw),HUES[st]);r+=1
        r=min(bottom-1,r+int(h>=15))
        c.bar(rx,r,rw-10,1,accent,"go:"+pid)
        c.put(rx+1,r,fit("↵ 切回",rw-11),BG,accent,True)
        c.button(rx+rw-9,r," R 命名 ","edit:"+pid,INK,CARD)
        r+=2
    else:
        c.put(rx,y,fit("选择上方助手或新建终端",rw),DIM);r=y+2
    if bottom-r>=2:
        c.put(rx,r,"Codex 周剩余额度",MINT,bold=True,n=rw)
        c.hit(rx,r,rw,1,"accounts")
        for i,account in enumerate(d.manager.items('codex')[:max(0,bottom-r-1)]):
            from accounts import meter
            remain=number(account['usage'].get("remainingPercent"))
            name=("● " if account['active'] else "○ ")+str(i+1)
            c.put(rx,r+1+i,name,MINT if account["active"] else DIM)
            c.put(rx+5,r+1+i,pct(remain),INK)
            meter(c,rx+12,r+1+i,rw-13,remain)
            c.hit(rx,r+1+i,rw,1,"usage:"+account["key"])
    if h>=20:
        c.put(1,h-2,"按数字进入",DIM,n=lw)
        c.put(rx,h-2,"终端内  Ctrl+B 再回车返回",DIM,n=rw)
    for lo,hi,menu in [(1,cut-1,[("U 账号","accounts",MINT),("M 远控","remote",LILAC)]),(cut+2,w-1,[("O 项目","folders",BLUE),("? 帮助","help",DIM)])]:
        for j,(label,k,tone) in enumerate(menu):
            step=(hi-lo)//2;xx=lo+step*j
            c.bar(xx,h-1,step-1,1,CARD,k)
            c.put(xx+(step-width(label))//2,h-1,fit(label,step-1),tone,CARD,True)


def launcher(c,d):
    w,h=c.w,c.h
    c.put(1,0,"HERDR",MINT,bold=True)
    if w>=48:c.put(8,0,fit(route(d),w-35),DIM)
    c.button(w-17,0," 0 测试 ","diagnose",MINT,CARD)
    end(c,0," ? 帮助 ","help",BLUE)
    if w>=39:c.button(w-26,0," / 搜索 ","find",LILAC,CARD)
    items=d.filtered()
    cap=h-1
    if h>=20 and not d.renaming and not d.find:
        if w>=48:
            c.scene(1,2,w-2,5,"dusk")
        else:
            text(c,3,"  iPhone  ·  Herdr Link",MINT)
        text(c,7,"◇  "+fit(clean(compact(project(d.ref()))),w-6,True),DIM)
        y=9
    else:y=1
    if d.renaming:
        text(c,y+1,"命名  "+fit(d.draft,w-12)+"▏",BLUE)
        text(c,y+2,"回车保存  ·  Esc 取消",DIM)
        buttons(c,h-1,[("保存","save",MINT),("取消","esc",PEACH)])
        return
    if d.find or d.only_alert or d.filter_kind or d.lane is not None:
        text(c,y,fit("搜索 "+d.query+"▏" if d.find else "筛选结果",w-13),MINT)
        end(c,y," Esc 返回 ","clear")
        y+=1
    else:
        depths=2 if h>=11 else 1
        if h>=11:
            text(c,y,"按数字接回会话  ·  无需回车" if items else "用键盘按 C / A / G 直接打开助手",DIM)
            y+=1
        bounds=[0,.215,.49,.8,1] if w>=46 else [0,.25,.5,.75,1]
        for i,(key,kind) in enumerate(KEYS.items()):
            x=1+round(bounds[i]*(w-2));wid=round(bounds[i+1]*(w-2))-x
            color=TONES[kind];bg=TINT[kind]
            label=NAMES.get(kind,"终端")
            if width(label)+2>wid:label=["Codex","Claude","Agy","终端"][i]
            if width(label)+2>wid:label=["CX","CC","AG","终端"][i]
            txt=key.upper()+" "+label
            c.bar(x,y,wid,depths,bg,"open:"+key)
            c.put(x+max(0,(wid-width(txt))//2),y,fit(txt,wid),color,bg,True)
            if depths==2:
                sub="切回" if kind and d.in_project(kind) and not d.new_mode else "新建"
                c.put(x+(wid-width(sub))//2,y+1,sub,INK,bg)
        y+=depths
    if h>=12:y+=1
    if y<h-4:
        c.put(1,y,f"会话  {len(items)}",INK,bold=True)
        if d.attention() and w>=45:end(c,y," B 待处理 "+str(len(d.attention()))+" ","alert",GOLD)
        elif not d.find and w>=36 and len(items)>0:c.put(w-13,y,"↑↓ 选择",DIM)
        y+=1
    help_row=h>=10
    foot=2 if h>=19 else 1
    limit=h-foot-int(help_row)
    room=max(1,limit-y)
    step=2 if room>=4 and (len(items)<=room//2 or room>=8) else 1
    visible=max(1,min(9,room//step))
    ix=next((i for i,p in enumerate(items) if p["pane_id"]==d.picked),0)
    d.first=max(0,min(ix,len(items)-visible,max(d.first,ix-visible+1)))
    for i,p in enumerate(items[d.first:d.first+visible],d.first):
        a=y+(i-d.first)*step
        pid=p["pane_id"];st=p["state"];tone=TONES.get(p["kind"],BLUE)
        bg=SEL if i==ix else CARD if step==2 and i%2==0 else BG
        c.bar(1,a,w-2,step,bg,"go:"+pid)
        c.put(2,a," "+c.number(pid)+" ",BG,tone,True)
        c.put(6,a,fit(p["desk_title"],w-19,True),INK,bg,True)
        c.put(w-12,a,MARKS[st]+" "+LABELS[st],HUES[st],bg,n=8)
        c.put(w-3,a,"›",tone,bg,True)
        if step==2:
            name=NAMES.get(p["kind"],p["kind"])
            details=("切回后用 fg 恢复" if st=="stopped" else
                     ((name+"  ·  " if name and name!=p['desk_title'] else "")+p['folder']))
            c.put(6,a+1,fit(details,w-12,True),DIM,bg)
            c.button(w-5,a+1," ···","edit:"+pid,DIM,bg)
    if not items:
        text(c,y,"没有匹配的会话" if d.find else "按 T 新建终端，或选上方助手",DIM)
    if y+len(items)*step<limit-1 and w>=38:
        c.put(1,limit-2,fit(d.manager.summary(),w-4),MINT)
        c.hit(1,limit-2,w-2,1,"accounts")
    if help_row:
        text(c,h-foot-1,"终端中  Ctrl+B 再回车返回首页" if w>=34 else "终端中 ^B 回车返回",DIM)
    menu=[("U 账号","accounts",MINT),("M 远控","remote",LILAC),("O 项目","folders",BLUE),("N 新开","new_mode",PEACH)]
    buttons(c,h-foot,menu)
    if foot==2:
        c.hit(0,h-1,1,1,"esc")
        for n,(_,cmd,_) in enumerate(menu):
            x=1+n*(w-2)//4
            c.bar(x,h-1,(n+1)*(w-2)//4-n*(w-2)//4-1,1,CARD,cmd)


def home(c,d):
    w,h=c.w,c.h
    c.put(1,0,"HERDR",LILAC,bold=True)
    hasroute=bool(d.connection.get("attached")) and w>=45
    c.put(8,0,fit(clean(compact(project(d.ref()))),w-23-(14 if hasroute else 0),True),DIM)
    if hasroute:c.put(w-26,0,fit(route(d),14),MINT)
    if w>=54:
        c.button(w-12,0," D ","duo",LILAC,CARD)
    if d.find or d.renaming or d.only_alert or d.filter_kind or d.lane is not None:end(c,0," ‹ 返回 ","esc")
    else:end(c,0," / 搜索 ","find")
    size=2 if h>=10 else 1
    widths=[.22,.27,.31,.2] if w>=48 else [.24,.26,.25,.25]
    a=1
    for i,(key,kind) in enumerate(KEYS.items()):
        right=(w-1) if i==3 else 1+round((w-2)*sum(widths[:i+1]))
        wid=right-a-1
        tone=TONES[kind];bg=TINT[kind]
        cap=NAMES.get(kind,'终端')
        if width(cap)+2>wid:cap=["Codex","Claude","Agy","终端"][i]
        label=fit(key.upper()+" "+cap,wid)
        c.bar(a,1,wid,size,bg,"open:"+key)
        c.put(a+max(0,(wid-width(label))//2),1,label,tone,bg,True)
        if size>1:
            mode="切回" if kind and d.in_project(kind) else "新建"
            c.put(a+max(0,(wid-width(mode))//2),2,mode,DIM,bg)
            if kind and wid>=10:c.button(right-3,2," +","force:"+key,tone,bg)
        a=right
    y=1+size
    if d.renaming:
        text(c,y,"命名 "+fit(d.draft,w-19)+"▏",MINT);end(c,y," ↵ 保存 ","save")
        text(c,y+2,"输入名称后回车 · Esc 取消",DIM)
        end(c,h-1," Esc 取消 ","esc")
        return
    if d.find or d.only_alert or d.filter_kind or d.lane is not None:
        text(c,y,fit("搜索 "+d.query+"▏" if d.find else "已筛选",w-14),MINT);end(c,y," Esc 全部 ","clear")
    else:
        text(c,y,"会话 "+str(len(d.rows)),INK)
        if d.attention():end(c,y," B 待处理 "+str(len(d.attention()))+" ","alert",GOLD)
        elif w>=43:end(c,y," ↑↓ 选择  ↵ 切换 ","enter")
    y+=1
    items=d.filtered()
    count=max(1,h-y-1)
    idx=next((i for i,p in enumerate(items) if p["pane_id"]==d.picked),0)
    d.first=max(0,min(idx,len(items)-count,max(d.first,idx-count+1)))
    for i,p in enumerate(items[d.first:d.first+count],d.first):
        sy=y+i-d.first;pid=p["pane_id"];st=p["state"];tone=HUES[st]
        bg=SEL if idx==i else BG
        c.bar(1,sy,w-2,1,bg,"go:"+pid)
        c.put(2,sy,c.number(pid),TONES.get(p["kind"],BLUE),bg,True)
        label=p["desk_title"]
        if w>=54 and p['kind'] in NAMES and NAMES[p['kind']]!=label:label+=" · "+NAMES[p['kind']]
        c.put(5,sy,fit(label,w-18,True),INK,bg,idx==i)
        c.put(w-11,sy,MARKS[st]+" "+LABELS[st],tone,bg)
    if not items:
        text(c,y,"没有匹配的会话" if d.find else "点上方助手或按字母启动",DIM)
    if h-y-len(items)>=3 and w>=41:
        text(c,h-3,d.manager.summary(),MINT);c.hit(1,h-3,w-2,1,"accounts")
        if w>=54 and not d.find:end(c,h-3," 目录 › ","folders",BLUE)
    if h-y-len(items)>=6 and not d.find:
        text(c,h-5,"数字切回 · Ctrl+B 后按回车返回首页" if w>=40 else "Ctrl+B 回车返回首页",QUIET)
    buttons(c,h-1,[("U 账号","accounts",MINT),("M 远控","remote",LILAC),("O 项目","folders",BLUE),("? 帮助","help",DIM)])
def quota(c,page):
    w=c.w;h=c.h
    title(c,"账号与用量")
    buttons(c,1,[("1 Codex","1",MINT if page.kind==0 else DIM),("2 Antigravity","2",LILAC if page.kind else DIM)])
    if page.confirm:
        text(c,2,"切换 Codex 默认账号",GOLD)
        text(c,3,page.confirm[2],INK)
        text(c,4,"桌面端可能重新启动，请先保存。",GOLD)
        if h>=8:text(c,5,"需在 Mac 上确认。",DIM)
        end(c,h-1," ↵ 请求本机确认 ","local_prompt");return
    rows=page.items()
    if not rows:text(c,3,"未找到账号",DIM);return
    cur=next((r for r in rows if r["key"]==page.selected),None)
    if not cur:
        cur=next((r for r in rows if r["active"]),rows[0])
        page.selected=cur["key"]
    allweek=all(weekly_only(r) for r in rows)
    text(c,2,"账号",DIM)
    c.put(w-21,2,"剩余",DIM)
    c.put(w-14,2,"重置" if allweek else "5 小时",DIM)
    n=max(1,h-7)
    ix=rows.index(cur);page.off=max(0,min(ix,len(rows)-n,max(page.off,ix-n+1)))
    for i,r in enumerate(rows[page.off:page.off+n],page.off):
        y=3+i-page.off
        bg=SEL if i==ix else BG
        c.bar(1,y,w-2,1,bg,"pick:"+r["key"])
        c.put(1,y,fit(("● " if r['active'] else "  ")+tag(r),w-23,True),MINT if r['active'] else INK,bg)
        value=number(r['usage'].get('remainingPercent'))
        short=number(r['usage'].get('fiveHourRemainingPercent'))
        c.put(w-21,y,pct(value) if value is not None else "—",INK,bg,True)
        extra=reset_text(r['usage'].get("resetsAt"),True) if allweek else (pct(short) if short is not None else "—")
        c.put(w-14,y,fit(extra,6),DIM,bg)
        if not r['active']:c.button(w-7,y," 切换 ","activate:"+r['key'],BG,LILAC if page.kind else BLUE)
    y=3+min(n,len(rows))
    if h-y>=3:
        label,remain,when=windows(cur)[0]
        msg="仅周额度" if weekly_only(cur) else label
        text(c,y,fit(msg+"  ·  重置 "+reset_text(when),w-2),DIM)
    if h-y>=4:
        text(c,y+1,"Mac 确认中…" if page.m.worker else page.m.note or "↑↓ 选择   S 切换，需在 Mac 确认",DIM)
    buttons(c,h-1,[("↑","up",BLUE),("↓","down",BLUE),("F 刷新","refresh",DIM),("S 切换","switch",MINT)])
def connections(c,page):
    w,h=c.w,c.h
    title(c,"远程控制",page.stage=="manual")
    buttons(c,1,[("1 本机","in",BLUE if not page.direction else DIM),("2 服务器","out",BLUE if page.direction else DIM)])
    if page.stage=="manual":
        text(c,3,"主机名 / user@host:端口",DIM)
        text(c,4,fit(page.edit,w-5,True)+"▏",BLUE)
        end(c,h-1," ↵ 选择方式 ","continue");return
    if page.stage in ("local","confirm"):
        if page.stage=="local":
            text(c,2,link_label(),MINT)
            lines=wrap("Termius · 用 Herdr Link 第 03 区地址，端口 22，用户名 herdr，密码留空。",w-2)
            for i,line in enumerate(lines[:h-4]):text(c,3+i,line)
            end(c,h-1," F 在 Mac 显示 Link ","link_app");return
        text(c,2,DESCR[page.kind][0],BLUE)
        target=page.target or compact(project(page.target_ref))
        text(c,3,fit(clean(target),w-2,True),INK)
        info=wrap(DESCR[page.kind][1]+" "+" ".join(command(page.kind,page.target)),w-2)
        cap=max(1,h-5)
        page.scroll=max(0,min(len(info)-cap,page.scroll))
        for i,line in enumerate(info[page.scroll:page.scroll+cap]):text(c,4+i,line)
        if page.scroll+cap>=len(info):end(c,h-1," Y 确认启动 ","confirm",MINT)
        else:end(c,h-1," ↓ 查看后续 ","down",DIM)
        return
    opts=page.options()
    start=3 if page.stage=="target" else 2
    if start==3:text(c,2,page.target,BLUE)
    cap=h-start-1
    page.off=max(0,min(page.line,len(opts)-cap,max(page.off,page.line-cap+1)))
    for i,(key,label,desc) in enumerate(opts[page.off:page.off+cap],page.off):
        y=start+i-page.off
        bg=SEL if i==page.line else BG
        c.bar(1,y,w-2,1,bg,"rc:"+key)
        keycap={"codex":"C","claude":"A","agy":"G","local":"H","manual":"+"}.get(key,"›")
        c.put(2,y,keycap,BLUE,bg)
        c.put(5,y,fit(label,w-8,True),INK,bg)
        if w>51:c.put(26,y,fit(desc,w-28),DIM,bg)
    buttons(c,h-1,[("↑","up",BLUE),("↓","down",BLUE),("↵ 选择","enter",MINT),("返回","esc",DIM)])
def render(c,d):
    if c.w<30 or c.h<7:
        text(c,0,"Herdr  /  请横屏",BLUE)
        text(c,1,"C Codex    A Claude",MINT)
        text(c,2,"G Antigravity",LILAC)
        text(c,3,"T 终端  Esc 返回",DIM)
    elif isinstance(d.subpage,Accounts):quota(c,d.subpage)
    elif isinstance(d.subpage,Remote):connections(c,d.subpage)
    elif d.view=="help":
        title(c,"快捷操作")
        for i,s in enumerate(["Q  返回    D  单栏 / 双栏","C / A / G  切换助手","N 再按 C / A / G  新开助手" if getattr(d,"independent",False) else "Shift + 字母  新开助手","U 账号    M 远控    I 手机","T 终端    O 目录    / 查找","Ctrl+B 回车  首页","Ctrl+B q  分离","↑↓ 选择    回车切换"][:c.h-2]):
            text(c,i+1,s,INK if i%2==0 else DIM)
    elif d.view=="dirs":
        title(c,"打开项目",d.find)
        text(c,1,fit(clean(compact(d.folder)),c.w-3,True),MINT)
        if d.find:text(c,2,"/ "+d.query+"▏",INK)
        else:c.button(1,2," ← 上级 ","parent",BLUE,CARD)
        names=d.filtered_dirs();cap=c.h-4
        d.dline=max(0,min(d.dline,len(names)-1))
        d.scroll=max(0,min(d.dline,len(names)-cap,max(d.scroll,d.dline-cap+1)))
        for i,p in enumerate(names[d.scroll:d.scroll+cap],d.scroll):
            y=i+3-d.scroll;bg=SEL if i==d.dline else BG
            c.bar(1,y,c.w-2,1,bg,"dir:"+str(i))
            c.put(2,y,fit(clean(p.name),c.w-5),INK,bg)
        end(c,c.h-1," O 打开当前目录 ","open_project",MINT)
    elif splitpoint(c,d) is not None:duo(c,d,splitpoint(c,d))
    elif getattr(d,"independent",False):launcher(c,d)
    else:home(c,d)

def diagnostic(c,d):
    w,h=c.w,c.h
    title(c,"输入测试")
    if w<26 or h<7:return
    text(c,1,"连接  "+route(d)+"    "+str(w)+"×"+str(h),DIM)
    y=3 if h>9 else 2
    key="✓ 键盘输入已到达" if d.checked_key else "按任意字母测试键盘"
    tap="✓ 触控事件已到达" if d.checked_tap else "请轻点此处测试触控"
    height=2 if h>=10 else 1
    for i,(t,active) in enumerate(((key,d.checked_key),(tap,d.checked_tap))):
        at=y+i*(height+1)
        tone=MINT if active else BLUE
        c.bar(1,at,w-2,height,TINT['codex'] if active else SEL)
        c.put(max(1,(w-width(t))//2),at,fit(t,w-2),tone,TINT['codex'] if active else SEL,True)
    if h>=12:text(c,h-4,"仅向 Mac 回报按键和触控是否到达。" if w>=36 else "只回报测试结果，不记录文字。",DIM)
    text(c,h-2,"若点按没反应，回首页按数字。",INK)
    end(c,h-1," Q 返回 ","esc",MINT)
