"""Phone layout. Keep the launcher, live sessions and quota navigation usable over SSH."""
from paint import (BG, CARD, SEL, INK, DIM, QUIET, BLUE, MINT, PEACH, LILAC, GOLD,
                   TONES, TINT, HUES, MARKS, width, fit, RULE)
from runtime import compact, clean, project, word, KEYS, NAMES
from accounts import Accounts, tag, number, weekly_only, pct, reset_text, resumes, windows
from frame import access,meter
from phone_page import PhonePage
from remote import Remote, DESCR, command, wrap
from settings_page import SettingsPage
from talk_page import TalkPage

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
def say(c,d):
    """The row for messages on a page that asks for a confirmation. They never cover what it says."""
    c.told=True
    if d.msg:
        c.bar(1,c.h-2,c.w-2,1,CARD)
        c.put(2,c.h-2,fit(d.msg,c.w-4),INK,CARD,True)
def whole(c,s,part,most):
    """What is confirmed, in full from row 3 on. Returns the row below, or 0 when there is no room for it."""
    used=c.spell(1,3,c.w-2,s,part,most=most)
    if used>most:
        text(c,3,"窗口再大一些才能确认",INK);return 0
    c.need={part:s}
    return 3+used
def route(d):
    info=d.connection
    if not info.get("attached"):return "本机"
    ms=info.get("rtt",0)
    return "已连接 "+str(ms)+"ms" if type(ms) is int and 0<ms<100000 else "已连接"

def warnings(c,d,bottom):
    """Answers that did not arrive. Above the buttons, until they are put away. Returns the new bottom."""
    rows=d.outcomes[-(1 if c.h<14 else 2):]
    for i,o in enumerate(rows):
        y=bottom-len(rows)+i
        c.bar(1,y,c.w-2,1,CARD,"noted:"+str(o["n"]))
        c.notes.append(o["n"])
        c.put(1,y,fit("! "+o["title"]+"  "+o["text"],c.w-10),PEACH,CARD)
        if i==0:c.put(c.w-8,y,"X 收起",INK,CARD,True);c.hit(c.w-8,y,6,1,"noted")
    return bottom-len(rows)

def mobile_size(c,d):
    info=d.connection
    # Link 1.3+ owns a separate PTY. Its geometry is not the Mac's viewport.
    # Keep the old heuristic for shared sessions and the explicit phone client.
    if not getattr(d,"independent",False):
        version=str(info.get("version","")).split(".")
        if len(version)>=2 and all(v.isascii() and v.isdigit() and len(v)<=6 for v in version[:2]):
            if (int(version[0]),int(version[1]))>=(1,3):return False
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
    if d.duo in ("single","dual"):return True
    if d.duo=="board":return c.w<60 or c.h<18
    # The home itself works from 60 by 20 on. Below that, or when the window
    # has the size of the phone that is attached, this layout takes over.
    return c.w<60 or c.h<20 or mobile_size(c,d)

def duo_controls(c,d,cut):
    from layout import place_name
    if d.trouble:
        c.put(1,0,fit(d.trouble,c.w-13),QUIET)
    else:
        c.put(1,0,"HERDR",LILAC,bold=True)
        c.put(8,0,place_name(d.place(),cut-10),DIM)
        c.put(cut+2,0,route(d),MINT,bold=True,n=c.w-cut-13)
    end(c,0," D 单栏 ","duo",BLUE)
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

def compact_usage(c,d,x,y,w):
    hint="刷新 " if w>=34 else ""
    c.key(x,y,"F",fit(hint+d.manager.summary(w-2-width(hint)),w-2),"refresh",tone=PEACH if d.manager.low() else MINT)

def question(c, d, item, w, room):
    from layout import LEVELS, plan_offer, request
    prompt = item["prompt"]
    if w >= 26 and room > 0 and not d.cramped and prompt and (prompt.get("freeText") is True or prompt["kind"] == "plan"):
        block = request(d, item, w, True, LEVELS[-1], " ", write_only=True)
        if len(block.rows) <= room:
            return block if prompt.get("freeText") is True else None
        if c.w >= 32:
            c.plan_offer = plan_offer(d, item)

def plan_key(c, step):
    return [("L 看计划" if step >= 9 else "L 计划" if step >= 7 else "L 看", "plan", INK)] if c.plan_offer else []

def paint_question(c, block, x, y, item):
    from layout import paint_block
    pid = item["pane_id"]
    if pid not in c.numbers:
        c.number(pid)
    index = c.numbers.index(pid)+1
    block.number(str(index) if index <= 9 else " ")
    return paint_block(c, block, x, y, True, 0, "pickrow:"+pid)

def duo(c,d,cut):
    from layout import LATER
    w,h=c.w,c.h
    for y in range(h):c.put(cut,y,"│",RULE)
    y=duo_controls(c,d,cut)
    if h>=18:y+=1
    left=1;lw=cut-2;rx=cut+2;rw=w-rx-1
    items=d.filtered();n=len(items)
    at=c.put(left,y,"会话 "+str(n),INK,bold=True)+2
    c.button(cut-9,y," / 搜索 ","find",BLUE,SEL)
    access(c,d,at,y,cut-10-at)
    heading=y
    c.put(rx,y,"任务详情" if n else "项目概览",INK,bold=True)
    if rw>32 and w>=66 and h>=18:c.button(w-12,y," V 看板 ","toggle",BLUE,CARD)
    y+=1
    if h>=17:
        c.put(left,y,"─"*lw,RULE);c.put(rx,y,"─"*rw,RULE);y+=1
    rh=2 if h>=14 else 1
    bottom=warnings(c,d,h-2 if h>=20 else h-1)
    cap=max(1,(bottom-y)//rh)
    idx=next((i for i,p in enumerate(items) if p["pane_id"]==d.picked),0)
    d.first=max(0,min(idx,n-cap,max(d.first,idx-cap+1)))
    if not items:
        c.put(left,y,"点上方入口启动",DIM,n=lw-1)
    for i,p in enumerate(items[d.first:d.first+cap],d.first):
        py=y+(i-d.first)*rh;pid=p["pane_id"]
        sel=idx==i;bg=SEL if sel else BG
        color=TONES.get(p["kind"],BLUE);st=p.get("outcome") or p["state"]
        c.bar(left,py,lw,rh,bg,"pickrow:"+pid if not sel else "go:"+pid)
        c.put(left+1,py,c.number(pid),color,bg,True)
        c.put(left+4,py,fit(p["desk_title"],lw-8,True),INK,bg,sel)
        c.put(left+lw-2,py,LATER if p["optional"] else MARKS[st],HUES[st],bg)
        if rh==2:c.put(left+4,py+1,fit(word(p)+" · "+p['folder'],lw-5),HUES[st],bg)
    block = question(c, d, items[idx], rw, bottom-y) if n else None
    if block:
        r=paint_question(c,block,rx,y,items[idx])+1
    elif n:
        item=items[idx];pid=item["pane_id"];st=item.get("outcome") or item["state"]
        accent=TONES.get(item['kind'],BLUE)
        c.put(rx,y,fit(NAMES.get(item["kind"],"终端"),rw-10),accent,bold=True)
        state=word(item)
        c.put(rx+rw-width(state)-1,y,state,HUES[st])
        label=item["desk_title"]
        if label==NAMES.get(item["kind"],"终端"):label=item["folder"]
        c.put(rx,y+1,fit(label,rw,True),INK,bold=True)
        r=y+2
        if r<bottom-1:
            c.put(rx,r,fit(clean(compact(project(item))),rw,True),DIM);r+=1
        detail=clean(item["asks"] or item["line"]) or {"needs_you":"打开会话处理","working":"正在工作","stopped":"输入 fg 回到前台"}.get(st,"")
        if r<bottom-2 and detail:c.put(rx,r,fit(detail,rw),HUES[st]);r+=1
        r=min(bottom-1,r+int(h>=15))
        c.bar(rx,r,rw-10,1,accent,"go:"+pid)
        c.put(rx+1,r,fit("↵ 切回",rw-11),BG,accent,True)
        c.button(rx+rw-9,r," R 命名 ","edit:"+pid,INK,CARD)
        r+=1
        if item["kind"]:
            c.bar(rx,r,rw,1,CARD,"talk:"+pid)
            c.put(rx+1,r,fit("空格 看回答，直接回复" if rw>=24 else "空格 看回答",rw-2),INK,CARD,True)
            r+=1
        r+=1
    else:
        c.put(rx,y,fit("选择上方助手或新建终端",rw),DIM);r=y+2
    rows=sorted(d.manager.weekly(),key=lambda row:not row[0]["active"])
    if bottom-r>=1+max(1,sum(a["active"] for a,_,_ in rows)):
        c.put(rx,r,"本周额度",MINT,bold=True,n=rw)
        c.hit(rx,r,rw,1,"refresh")
        c.key(rx+rw-6,r,"F","刷新","refresh")
        if not rows and d.manager.refreshing:c.put(rx,r+1,"正在刷新",DIM)
        for i,(account,name,remain) in enumerate(rows[:bottom-r-1]):
            short=account["active"] and d.manager.short(account,name,remain)
            status=f"5 小时 {short[0]}%" if short else d.manager.updated(account)
            if short and short[1] and rw>=34:status+=" "+resumes(short[1])
            at=c.right(rx+rw,r+1+i,status,PEACH if short else DIM)
            at=c.right(at-1,r+1+i,pct(remain) if remain is not None else "—",INK)
            end_at=c.put(rx,r+1+i,name,MINT if account["active"] else DIM,n=at-rx-1)
            meter(c,end_at+1,r+1+i,at-end_at-2,remain)
            c.hit(rx,r+1+i,rw,1,"usage:"+account["key"])
    else:
        compact_usage(c,d,rx,r if r<bottom else heading,rw)
    if h>=20:c.put(1,h-2,"─"*(w-2),RULE)
    for lo,hi,menu in [(1,cut-1,plan_key(c,(cut-2)//3)+[("U 账号","accounts",MINT),("M 远控","remote",LILAC)]),(cut+2,w-1,[("O 项目","folders",BLUE),*[(", 设置","settings",DIM)]*(w-cut>=26),("? 帮助","help",DIM)])]:
        for j,(label,k,tone) in enumerate(menu):
            step=(hi-lo)//len(menu);xx=lo+step*j
            c.bar(xx,h-1,step-1,1,CARD,k)
            c.put(xx+(step-width(label))//2,h-1,fit(label,step-1),tone,CARD,True)


def home(c,d):
    from layout import LATER, place_name, tail
    w,h=c.w,c.h
    if d.trouble:
        c.put(1,0,fit(d.trouble,w-13),QUIET)
    else:
        c.put(1,0,"HERDR",LILAC,bold=True)
        hasroute=bool(d.connection.get("attached")) and w>=45
        c.put(8,0,place_name(d.place(),w-23-(14 if hasroute else 0)),DIM)
        if hasroute:c.put(w-26,0,fit(route(d),14),MINT)
    if w>=54:
        c.button(w-12,0," D ","duo",LILAC,CARD)
    if d.listing():end(c,0," ‹ 返回 ","esc")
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
        text(c,y,"命名 "+tail(d.draft,w-19)+"▏",MINT);end(c,y," ↵ 保存 ","save")
        text(c,y+2,"输入名称后回车 · Esc 取消" if d.rename_target() else "这个会话已经关闭 · Esc 结束",DIM)
        end(c,h-1," Esc 取消 ","esc")
        return
    if d.filtering() or d.find:
        done=(" Tab 停在这里 " if w>=46 else " Tab 完成 ") if d.find and d.query else ""
        prefix="搜索 " if w>=40 else "/ "
        cursor="▏" if d.find else ""
        query=tail(d.query,w-13-width(done+prefix+cursor))
        text(c,y,prefix+query+cursor if d.find or d.query else "已筛选",MINT);end(c,y," Esc 全部 ","clear")
        if done:c.button(w-12-width(done),y,done,"found",INK,CARD)
    else:
        at=c.put(1,y,"会话 "+str(len(d.rows)),INK)+2
        right=" B 需要你 "+str(len(d.attention()))+" " if d.attention() else " ↵ 切换 " if w>=43 else ""
        if right:end(c,y,right,"alert" if d.attention() else "enter",GOLD if d.attention() else BLUE)
        edge=w-width(right)-2
        look=" 空格 看回答 "
        if edge-width(look)-at>=9 and d.rows:
            edge-=width(look)
            c.button(edge,y,look,"talk",BLUE,CARD)
            edge-=1
        access(c,d,at,y,edge-at)
    y+=1
    items=d.filtered()
    bottom=warnings(c,d,h-1)
    if bottom-y>=2:
        bottom-=1
        show_dir=w>=54 and not d.find
        compact_usage(c,d,1,bottom,w-2-(10 if show_dir else 0))
        if show_dir:end(c,bottom," 目录 › ","folders",BLUE)
    count=max(1,bottom-y)
    idx=next((i for i,p in enumerate(items) if p["pane_id"]==d.picked),0)
    block=question(c,d,items[idx],w-2,bottom-y) if items else None
    if block:
        count-=len(block.rows)
    d.first=max(0,min(idx,len(items)-count,max(d.first,idx-count+1)))
    for i,p in enumerate(items[d.first:d.first+count],d.first):
        sy=y+i-d.first;pid=p["pane_id"];st=p.get("outcome") or p["state"];tone=HUES[st]
        bg=SEL if idx==i else BG
        c.bar(1,sy,w-2,1,bg,"go:"+pid)
        c.put(2,sy,c.number(pid),TONES.get(p["kind"],BLUE),bg,True)
        label=p["desk_title"]
        if w>=54 and p['kind'] in NAMES and NAMES[p['kind']]!=label:label+=" · "+NAMES[p['kind']]
        c.put(5,sy,fit(label,w-18,True),INK,bg,idx==i)
        draft=st in ("done","idle") and d.talks.draft(p.get("terminal_id"))
        c.put(w-11,sy,(LATER if p["optional"] else MARKS[st])+" "+("有草稿" if draft else word(p)),tone,bg)
        if p["kind"]:c.hit(w-11,sy,10,1,"talk:"+pid)
    if not items:
        text(c,y,"没有匹配的会话" if d.find else "点上方助手或按字母启动",DIM)
    if block:
        paint_question(c,block,1,y+min(count,len(items)-d.first),items[idx])
    elif bottom-y-len(items)>=4 and not d.find and bottom==h-2:
        text(c,h-5,"数字切回 · Ctrl+B 后按回车返回首页" if w>=40 else "Ctrl+B 回车返回首页",QUIET)
    menu=[("U 账号","accounts",MINT),("M 远控","remote",LILAC),("O 项目","folders",BLUE),*[(", 设置","settings",DIM)]*(w>=37),("? 帮助","help",DIM)]
    buttons(c,h-1,plan_key(c,(w-2)//(len(menu)+1))+menu)
def quota(c,page):
    w=c.w;h=c.h
    title(c,"账号与用量")
    buttons(c,1,[("1 Codex","1",MINT if page.kind==0 else DIM),("2 Antigravity","2",LILAC if page.kind else DIM)])
    if page.confirm:
        text(c,2,"切换 "+("Antigravity" if page.kind else "Codex")+" 默认账号",GOLD)
        say(c,page.d)
        y=whole(c,page.confirm[2],"account",h-5)
        if not y:return
        for s,fg in ([] if page.kind else [("桌面端可能重新启动，请先保存。",GOLD)])+[("需在 Mac 上确认。",DIM)]:
            if y<h-2:text(c,y,s,fg);y+=1
        end(c,h-1," ↵ 请求本机确认 ","local_prompt")
        c.wants=page.consent();return
    rows=page.items()
    if not rows:
        text(c,3,"正在刷新" if ("codex","agy")[page.kind] in page.m.refreshing else "未找到账号",DIM)
        end(c,h-1," F 刷新 ","refresh");return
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
        text(c,y,fit(page.m.updated(cur)+"  "+msg+"  ·  重置 "+reset_text(when),w-2),DIM)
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
            loaded,name=page.info or (None,"")
            text(c,2,{True:"系统 SSH 已经打开",False:"系统 SSH 没有打开",None:"系统 SSH"}[loaded],MINT)
            lines=wrap("开关在 系统设置，通用，共享，远程登录。在另一台电脑上运行：",w-2)+wrap("ssh -t "+(name or "用户@主机")+" /opt/homebrew/bin/herdr",w-2)
            for i,line in enumerate(lines[:h-4]):text(c,3+i,line)
            return
        text(c,2,DESCR[page.kind][0],BLUE)
        say(c,page.d)
        top=whole(c,page.where(),"target",h-6)
        if not top:return
        info=wrap(DESCR[page.kind][1]+" "+" ".join(command(page.kind,page.target)),w-2)
        cap=max(1,h-top-2)
        page.scroll=max(0,min(len(info)-cap,page.scroll))
        for i,line in enumerate(info[page.scroll:page.scroll+cap]):text(c,top+i,line)
        if page.scroll+cap>=len(info):
            end(c,h-1," Y 确认启动 ","confirm",MINT)
            c.wants=page.consent()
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
        keycap={"codex":"C","claude":"A","agy":"G","local":"H","sshd":"S","manual":"+"}.get(key,"›")
        c.put(2,y,keycap,BLUE,bg)
        c.put(5,y,fit(label,w-8,True),INK,bg)
        if w>51:c.put(26,y,fit(desc,w-28),DIM,bg)
    buttons(c,h-1,[("↑","up",BLUE),("↓","down",BLUE),("↵ 选择","enter",MINT),("返回","esc",DIM)])
def render(c,d):
    if c.w<30 or c.h<7:
        # Nothing can be read here, so nothing can be started either.
        text(c,0,"窗口太小",INK)
        text(c,1,"放大后再用" if not (d.view or d.subpage) else "Esc 返回",DIM)
    elif isinstance(d.subpage,Accounts):quota(c,d.subpage)
    elif isinstance(d.subpage,Remote):connections(c,d.subpage)
    elif isinstance(d.subpage,(PhonePage,SettingsPage,TalkPage)):d.subpage.draw(c,small=True)
    elif d.view=="help":
        title(c,"快捷操作")
        for i,s in enumerate(["Q  返回    D  单栏 / 双栏","C / A / G  切换助手","Shift + 字母  新开助手","U 账号   M 远控   I 手机   , 设置","T 终端    O 目录    / 查找","↑↓ 选择    回车切换","空格  看回答，直接回复","Ctrl+B 回车  首页","Ctrl+B q  分离"][:c.h-2]):
            text(c,i+1,s,INK if i%2==0 else DIM)
    elif d.view=="dirs":
        title(c,"打开项目",d.find)
        text(c,1,fit(clean(compact(d.folder)),c.w-3,True),MINT)
        if d.find:text(c,2,"/ "+d.query+"▏",INK)
        else:
            at=c.button(1,2," ← 上级 ","parent",BLUE,CARD)
            if d.loading:c.put(at+2,2,"正在读取",DIM)
        names=d.filtered_dirs();cap=c.h-4
        d.dline=max(0,min(d.dline,len(names)-1))
        d.scroll=max(0,min(d.dline,len(names)-cap,max(d.scroll,d.dline-cap+1)))
        for i,p in enumerate(names[d.scroll:d.scroll+cap],d.scroll):
            y=i+3-d.scroll;bg=SEL if i==d.dline else BG
            c.bar(1,y,c.w-2,1,bg,"dir:"+str(i))
            c.put(2,y,fit(clean(p.name),c.w-5),INK,bg)
        end(c,c.h-1," O 打开当前目录 ","open_project",MINT)
    elif splitpoint(c,d) is not None:duo(c,d,splitpoint(c,d))
    else:home(c,d)
