"""Responsive terminal layouts and their mouse hit regions."""
from pathlib import Path
import time
from accounts import home_usage
import mobile
from remote import link_label
from paint import (Canvas, width, fit, mix, BG, CARD, SEL, INK, DIM,
                   QUIET, FAINT, RULE, MINT, PEACH, BLUE, LILAC, GOLD, TONES, TINT, HUES, MARKS)
from runtime import (BASE, NAMES, KEYS, LABELS, clean, compact, display_dir, project)

def right(c,x,y,w,text,color=DIM,bg=BG,act=None):
    if width(text)>w:return
    pos=x+w-width(text)
    if act:c.button(pos,y,text,act,color,bg)
    else:c.put(pos,y,text,color,bg)

def tabs(c,d,x,y,w,h):
    fourth=w>=89
    n=4 if fourth else 3
    gap=2 if w>=78 else 1
    usable=w-gap*(n-1)
    for i,(key,kind) in enumerate(list(KEYS.items())[:n]):
        a=x+usable*i//n+gap*i
        size=(i+1)*usable//n-i*usable//n
        title=NAMES.get(kind,"终端")
        if size<17 and kind=="claude":title="Claude"
        if size<16 and kind=="agy":title="Agy"
        tone=TONES[kind]
        bg=TINT[kind]
        matches=d.in_project(kind) if kind else []
        state=matches[0]["state"] if matches else ""
        info=("切回会话" if matches else "新建会话") if kind else "新建标签"
        if len(matches)>1:info=f"选择会话 · {len(matches)}"
        if h==1:
            text=fit(f" {key.upper()} {title}",size)
            c.bar(a,y,size,1,bg,"open:"+key)
            c.put(a,y,text,tone,bg,True)
            continue
        c.bar(a,y,size,h,bg,"open:"+key)
        big=size>=19 and h>=4
        py=y+1 if h>=4 else y
        if h>=4:
            c.put(a,y,"▔"*size,mix(bg,tone,.56),bg)
        if big:
            c.put(a+2,py," "+key.upper()+" ",BG,tone,True)
            c.put(a+6,py,title,INK,bg,True,n=size-7)
        else:
            c.put(a+1,py,key.upper(),tone,bg,True)
            c.put(a+3,py,title,INK,bg,True,n=size-3)
        by=y+h-2 if h>=4 else py+1
        if h==3:by=y+1
        if big:
            c.put(a+2,by,MARKS.get(state,"›"),HUES.get(state,tone),bg,True)
            p=a+6
        else:p=a+1
        if width(info)>size-(p-a)-3:
            info="切回" if matches else "新建"
        c.put(p,by,info,tone,bg,n=size-(p-a)-2)
        if kind:
            c.button(a+size-3,by," + ","force:"+key,tone,bg)
            if h>=4:c.hit(a+size-4,by-1,4,2,"force:"+key)
        else:c.put(a+size-3,by," ↗ ",tone,bg)

def top(c,d,x,w,h):
    big=h>=32 and w>=58
    scene_h=8 if h>=42 else 7 if h>=36 else 6
    if big:
        y=1
        c.scene(x,y,w,scene_h,"dusk")
        total=sum(bool(p["kind"]) for p in d.rows);pending=len(d.attention())
        sub=f"{total} 个助手  ·  "+(f"{pending} 个待处理" if pending else f"{len(d.rows)} 个会话")
        c.put(x+(3 if w>=91 else 2),y+scene_h-2 if scene_h>=7 else y+scene_h-1,sub,"d2d4f0","252942",n=27)
        y+=scene_h+1
    else:
        y=0 if h<24 else 1
    path=compact(project(d.ref()))
    label="主目录  ~" if path=="~" else clean(path)
    if w>=83:
        actions=[(" "+d.manager.summary()+" ","accounts",MINT),(" M 远控 ","remote",LILAC),(" O 打开项目 ","folders",BLUE)]
    elif w>=53:
        actions=[(" U 账号 ","accounts",MINT),(" M 远控 ","remote",LILAC),(" O 项目 ","folders",BLUE)]
    else:
        actions=[(" U ","accounts",MINT),(" M ","remote",LILAC),(" O ","folders",BLUE)]
    if w>=109:
        actions.insert(1,(" "+link_label()+" ","iphone",LILAC))
    if w<89:actions.insert(0,(" T 终端 " if w>=44 else " T ","open:t",MINT))
    
    boundary=x+w
    for text,act,color in reversed(actions):
        boundary-=width(text)
        c.button(boundary,y,text,act,color,CARD)
        boundary-=1
    c.put(x,y,"◆",LILAC,bold=True)
    c.put(x+3,y,label,INK,bold=True,n=boundary-x-4,middle=True)
    c.hit(x,y,max(1,boundary-x-3),1,"folders")
    y+=2 if h>=24 else 1
    th=5 if h>=39 and w>=65 else 4 if h>=25 else 2 if h>=17 else 1
    tabs(c,d,x,y,w,th)
    return y+th+1

def session_list(c,d,x,y,w,bottom):
    height=bottom-y
    items=d.filtered()
    if d.find:
        c.bar(x,y,w,1,CARD)
        c.put(x+1,y,"/ "+fit(d.query,max(3,w-12))+"▏",BLUE,CARD,True,n=w-9)
        c.button(x+w-6,y," Esc ","clear",DIM,CARD)
    else:
        title="切换会话" if not d.filter_kind else NAMES[d.filter_kind]
        if d.only_alert:title="待处理"
        if d.lane is not None:title=("待处理","运行中","已完成","空闲与终端")[d.lane]
        c.put(x,y,title,INK,bold=True)
        c.put(x+width(title)+1,y,str(len(items)),QUIET)
        right(c,x,y,w," / 搜索 ",BLUE,CARD,"find")
        if (d.only_alert or d.filter_kind or d.lane is not None) and w>=31:
            right(c,x,y,w-10," 全部 ",LILAC,CARD,"clear")
        elif d.attention() and w>=34:
            right(c,x,y,w-10," 待处理 "+str(len(d.attention()))+" ",GOLD,CARD,"alert")
    y+=1
    if height>=5:c.put(x,y,"─"*w,RULE);y+=1
    room=bottom-y
    if room<1:return
    if not items:
        msg="没有匹配的会话" if d.forced_list() else "点击上方助手，开始新会话"
        if d.only_alert and not d.attention():msg="暂无待处理的任务"
        c.put(x+1,y,msg,DIM,n=w-2)
        return
    ix=next((i for i,p in enumerate(items) if p["pane_id"]==d.picked),0)
    step=3 if room>=8 else 2 if room>=4 else 1
    if len(items)>=6 and room<18:step=2 if room>=6 else 1
    count=max(1,room//step)
    d.first=max(0,min(ix,max(0,len(items)-count),max(d.first,ix-count+1)))
    for i,p in enumerate(items[d.first:d.first+count],d.first):
        off=y+(i-d.first)*step
        pid=p["pane_id"];kind=p["kind"];st=p["state"]
        active=i==ix;bg=SEL if active else BG
        color=TONES.get(kind,BLUE)
        state=LABELS[st] if st!="shell" else "Shell"
        if d.renaming==pid:
            c.bar(x,off,w,min(2,step),CARD)
            c.put(x+1,off,"命名  "+fit(d.draft,w-10)+"▏",BLUE,CARD,True)
            if step>=2:c.put(x+1,off+1,"回车保存   Esc 取消",DIM,CARD,n=w-2)
            continue
        c.bar(x,off,w,min(2,step),bg,"go:"+pid)
        if active:
            for row in range(min(2,step)):c.put(x,off+row,"▌",color,bg)
        c.put(x+2,off,c.number(pid),color,bg,True)
        name=p["desk_title"]
        if kind and name!=NAMES.get(kind) and w>54:name+="  ·  "+NAMES.get(kind,kind)
        n=width(state)
        c.put(x+5,off,fit(name,w-13-n),INK,bg,True)
        c.put(x+w-n-6,off,MARKS[st]+" "+state,HUES[st],bg,True)
        c.put(x+w-2,off,"›",color if active else QUIET,bg)
        if step>=2:
            detail=compact(project(p))
            if detail=="~":detail="主目录"
            if st=="stopped":detail="切回原终端，输入 fg 后回车"
            elif st=="blocked":detail="点击查看问题或授权请求"
            elif st=="done":detail="点击查看结果"
            elif len(d.s["workspaces"])>1 and p["space"] not in ("~",detail):
                detail=p["space"]+"  ·  "+detail
            c.put(x+5,off+1,fit(clean(detail),w-11,True),GOLD if st in ("stopped","blocked") else DIM,bg)
            c.button(x+w-5,off+1," ··· ","edit:"+pid,DIM,bg)
    if len(items)>count:
        c.put(x+w-1,y+int((room-1)*ix/max(1,len(items)-1)),"▐",BLUE)

def locations(c,d,x,y,w,bottom):
    places=d.shortcuts()
    c.put(x,y,"项目与目录",INK,bold=True)
    right(c,x,y,w," O 浏览 ",BLUE,CARD,"folders")
    c.put(x,y+1,"─"*w,RULE)
    y+=2
    for i,(name,path) in enumerate(places):
        if y>=bottom:break
        current=str(path)==project(d.ref())
        bg="262c43" if current else BG
        c.bar(x,y,w,1,bg,"place:"+str(i))
        c.put(x+1,y,"◆" if current else "◇",LILAC if current else QUIET,bg)
        c.put(x+4,y,fit(name,w-9),INK if current else DIM,bg,current)
        c.put(x+w-3,y,"›",BLUE,bg)
        y+=2 if bottom-y>=2*(len(places)-i)-1 else 1

def board(c,d,x,y,w,bottom):
    """Three task lanes plus a separate strip for shells, idle agents and unknowns."""
    lanes=d.groups()
    tasks=lanes[:3]
    rest=lanes[3]
    c.nav=[[p["pane_id"] for p in lane] for lane in lanes]
    c.put(x,y,"任务看板",INK,bold=True)
    active=sum(len(g) for g in tasks)
    c.put(x+10,y,str(active),DIM)
    right(c,x,y,w," V 列表 ",BLUE,CARD,"toggle")
    right(c,x,y,w-10," / 搜索 ",DIM,CARD,"find")
    if w>=60 and tasks[0]:right(c,x,y,w-20," B 待处理 ",GOLD,CARD,"alert")
    y+=2 if bottom-y>=14 else 1
    room=bottom-y
    biggest=max(map(len,tasks))
    place_height=3 if room>=16 and biggest<3 else 0
    rest_height=(5 if room>=13 else 3) if rest else 0
    max_lane=room-rest_height-place_height
    height=min(max_lane, max(7 if biggest==0 else 9,4+biggest*5))
    if max_lane-height<=1:height=max_lane
    if biggest==0 and room>=15:height=min(height,8)
    gap=2 if w>=82 else 1
    use=w-gap*2
    header_space=3 if height>=8 else 2
    body=height-header_space
    # Fit multiple cards without hiding the selected one. Scroll only overflowing lanes.
    step=5 if body>=5 and (biggest<=body//5 or body>=10) else 4 if body>=4 else 3
    if biggest>=3 and body>=9 and body//3>=biggest:step=3
    count=max(1,body//step)
    panel="1a1c2e"
    for col,group in enumerate(tasks):
        tone=(PEACH,LILAC,MINT)[col]
        name=("待处理" if any(p["state"]=="stopped" for p in group) else "待确认","运行中","已完成")[col]
        mark=("◆","●","✓")[col]
        at=x+use*col//3+gap*col
        tw=use*(col+1)//3-use*col//3
        c.bar(at,y,tw,height,panel)
        c.put(at,y,"▔"*tw,tone,panel)
        c.put(at+2,y+1,mark+"  "+name,tone,panel,True)
        right(c,at,y+1,tw-2,f"{len(group):02d}",tone,panel)
        if group:c.hit(at,y,tw,2,"lane:"+str(col))
        if not group:
            blank=("暂无待确认请求","暂无运行任务","暂无新结果")[col]
            cy=y+max(3,(height+2)//2)
            c.put(at+max(1,(tw-width(blank))//2),cy,blank,QUIET,panel,n=tw-2)
            if height>=8:
                icon=("◇ ◇","· · ·","─ ✓ ─")[col]
                c.put(at+(tw-width(icon))//2,cy-2,icon,mix(panel,tone,.7),panel)
            continue
        ix=next((i for i,p in enumerate(group) if p["pane_id"]==d.picked),None)
        off=d.scrolls[col]
        if ix is not None:off=min(ix,max(off,ix-count+1))
        off=d.scrolls[col]=max(0,min(off,len(group)-count))
        for j,p in enumerate(group[off:off+count]):
            n=y+header_space+j*step
            pid=p["pane_id"];kind=p["kind"];state=p["state"]
            selected=pid==d.picked
            color=TONES.get(kind,BLUE)
            bg=mix("2c304c",tone,.105) if selected else "25283e"
            pos=at+1;cw=tw-2
            cardh=min(step-1,y+height-n)
            c.bar(pos,n,cw,cardh,bg,"go:"+pid)
            for i in range(cardh):
                c.put(pos,n+i,"▌" if selected else "▏",tone if selected else mix(bg,tone,.5),bg)
            num=c.number(pid)
            title=p["desk_title"]
            agent=NAMES.get(kind,kind.title())
            if title==agent:title=p["folder"] if p["folder"]!=agent else p["space"]
            if state=="stopped":title="已暂停 · "+title
            if state=="background":title="后台 · "+title
            if state=="booting":title="启动中 · "+title
            c.put(pos+2,n,fit(agent,cw-6),color,bg,True)
            c.put(pos+cw-3,n,num,INK if selected else DIM,bg)
            if cardh>=2:c.put(pos+2,n+1,fit(clean(title),cw-4,True),INK,bg,True)
            if cardh>=3:
                text=compact(project(p)) if state!="stopped" else "切回后输入 fg"
                if text=="~":text="主目录"
                if state not in ("stopped","background","booting") and p["desk_title"]!=agent:
                    text=p["folder"] if p["space"] in ("~",p["folder"]) else p["space"]+"  /  "+p["folder"]
                c.put(pos+2,n+2,fit(clean(text),cw-6,True),GOLD if state=="stopped" else DIM,bg)
                c.put(pos+cw-3,n+2,"›",tone,bg)
            if cardh>=4:
                note={"blocked":"查看请求","stopped":"返回终端","done":"查看结果","working":"查看进度",
                      "booting":"查看启动","background":"返回终端"}.get(state,"切回会话")
                c.put(pos+2,n+3,note+" ↗",tone,bg,n=cw-6)
                c.button(pos+cw-5,n+3," ··· ","edit:"+pid,DIM,bg)
        if len(group)>count:
            c.put(at+tw-1,y+header_space+int((body-1)*off/max(1,len(group)-count)),"▐",tone,panel)
            if height>=6:right(c,at,y+height-1,tw-1,f" {off+1}–{off+count} / {len(group)} ",tone,panel,"lane:"+str(col))
    y+=height
    if rest:
        sy=y+1 if rest_height==5 else y
        c.put(x,sy,"空闲与终端",DIM,bold=True)
        c.put(x+12,sy,str(len(rest)),QUIET)
        c.hit(x,sy,15,1,"lane:3")
        right(c,x,sy,w,"查看全部 ›",BLUE,BG,"lane:3")
        cap=max(1,min(4,w//22))
        ix=next((i for i,p in enumerate(rest) if p["pane_id"]==d.picked),0)
        off=d.scrolls[3]=max(0,min(ix,len(rest)-cap,max(d.scrolls[3],ix-cap+1)))
        amount=min(cap,len(rest))
        stride=(w+2)//amount
        for j,p in enumerate(rest[off:off+amount]):
            a=x+j*stride;tw=stride-2 if j<amount-1 else x+w-a
            ty=sy+1;rh=2 if rest_height==5 else 1
            pid=p["pane_id"];tone=TONES.get(p["kind"],BLUE)
            bg=SEL if d.picked==pid else CARD
            c.bar(a,ty,tw,rh,bg,"go:"+pid)
            if pid==d.picked:
                for i in range(rh):c.put(a,ty+i,"▌",tone,bg)
            c.put(a+2,ty,c.number(pid),tone,bg,True)
            name=p["desk_title"];state=LABELS[p["state"]]
            agent=NAMES.get(p["kind"],p["kind"])
            if agent and agent!=name and tw>38:name+="  ·  "+agent
            c.put(a+5,ty,fit(name,tw-13),INK,bg,True)
            right(c,a,ty,tw-2,state if p["kind"] else "Shell",tone,bg)
            if rh>1:
                detail="主目录  ~" if project(p)==str(BASE) else compact(project(p))
                c.put(a+5,ty+1,fit(clean(detail),tw-12,True),DIM,bg)
                c.button(a+tw-5,ty+1," ··· ","edit:"+pid,DIM,bg)
        y+=rest_height
    if bottom-y>=4 and home_usage(c,d.manager,x,y+1,w):
        y+=2
    if bottom-y>=2:
        py=min(bottom-1,y+1)
        c.put(x,py,"常用目录",DIM)
        places=d.shortcuts()[:min(6,max(1,(w-12)//12))]
        size=(w-10)//len(places)
        for i,(name,path) in enumerate(places):
            a=x+10+i*size;tw=size-1
            label=fit(name,tw-2,True)
            c.bar(a,py,tw,1,CARD,"place:"+str(i))
            c.put(a+(tw-width(label))//2,py,label,BLUE,CARD)

def dashboard(c,d):
    W,H=c.w,c.h
    pad=max(2 if W>52 else 1,min(5,W//35),(W-164)//2)
    w=W-2*pad;x=pad
    if W<34 or H<13:
        c.put(1,0,"Herdr",BLUE,bold=True)
        for y,(key,kind) in enumerate(KEYS.items(),1):
            if y>=H:break
            c.button(1,y," "+key.upper()+"  "+NAMES.get(kind,"终端")+" ","open:"+key,TONES[kind],TINT[kind])
        if H>6:c.button(1,6," U 账号 ","accounts",MINT,CARD)
        if H>7:c.button(1,7," I 手机 ","iphone",BLUE,CARD)
        if H>9:c.put(1,9,"横屏可查看会话",DIM)
        return
    y=top(c,d,x,w,H)
    bottom=H-3 if H>=21 else H-1
    can_board=w>=62 and bottom-y>=12
    if can_board and not d.listing():
        board(c,d,x,y,w,bottom)
    elif W>=108 and H>=26:
        rw=max(31,min(43,int(w*.29)));gap=5
        left=w-rw-gap
        session_list(c,d,x,y,left,bottom)
        sep=x+left+2
        for k in range(y,bottom):c.put(sep,k,"│",RULE)
        locations(c,d,x+w-rw,y,rw,bottom)
    else:
        session_list(c,d,x,y,w,bottom)
    if H>=21:c.put(x,H-3,"─"*w,RULE)
    fy=H-2 if H>=21 else H-1
    if d.renaming:
        c.put(x,fy,"↵ 保存名称   Esc 取消",BLUE)
    elif d.find or d.only_alert or d.filter_kind or d.lane is not None:
        c.put(x,fy,"↑↓ 选择   ↵ 切换   Esc 返回全部",BLUE,n=w)
    else:
        controls=[("↑↓ 选择","down"),("↵ 切换","enter")]
        if can_board:controls.append(("V 看板" if d.listing() else "V 列表","toggle"))
        controls+=[("R 命名","rename"),("Shift + 字母  新开","help"),("Ctrl+B  ↵ 返回首页","help")]
        a=x
        for label,cmd in controls:
            if a+width(label)>x+w-9:break
            c.put(a,fy,label,DIM)
            c.hit(a,fy,width(label),1,cmd)
            a+=width(label)+3
        right(c,x,fy,w," ? 帮助 ",BLUE,CARD,"help")

def folder_browser(c,d):
    x=max(1,(c.w-104)//2);w=c.w-2*x
    y=1 if c.h>=16 else 0
    c.put(x,y,"项目目录",INK,bold=True)
    right(c,x,y,w," Esc 返回 ",BLUE,CARD,"esc")
    y+=2
    c.put(x,y,fit(clean(compact(d.folder)),w,True),MINT,bold=True)
    y+=1 if c.h<16 else 2
    c.button(x,y," ← 上级 ","parent",DIM)
    right(c,x,y,w," O 打开当前目录 ",MINT,"203b3e","open_project")
    if w>42:c.button(x+10,y," ~ 主目录 ","root",DIM)
    y+=2
    if d.find:
        c.put(x,y,fit("搜索   "+d.query+"▏",w),BLUE,bold=True)
    else:
        c.put(x,y,f"子目录  {len(d.dirs)}",DIM)
        right(c,x,y,w," / 筛选 ",BLUE,CARD,"find")
    y+=1;c.put(x,y,"─"*w,RULE);y+=1
    names=d.filtered_dirs()
    count=max(0,c.h-y-3)
    d.dline=max(0,min(d.dline,len(names)-1))
    d.scroll=max(0,min(d.dline,max(0,len(names)-count),max(d.scroll,d.dline-count+1)))
    for i,path in enumerate(names[d.scroll:d.scroll+count],d.scroll):
        row=y+i-d.scroll;sel=d.dline==i;bg=SEL if sel else BG
        c.bar(x,row,w,1,bg,"dir:"+str(i))
        c.put(x+1,row,"›" if sel else "·",BLUE,bg,True)
        c.put(x+4,row,fit(clean(path.name),w-9),INK if sel else DIM,bg)
        c.put(x+w-2,row,"›",BLUE,bg)
    if not names:c.put(x,y,"没有匹配的子目录" if d.query else "当前目录没有可见子文件夹",QUIET,n=w)
    c.put(x,c.h-2,fit("↑↓ 选择   ↵ 进入    Esc 退出筛选" if d.find else "↑↓ 选择   ↵ 进入    O 打开项目   / 筛选",w),DIM)

def guide(c,d):
    x=max(1,(c.w-82)//2);w=c.w-2*x
    top=1 if c.h<25 else 3
    c.put(x,top,"快捷操作",INK,bold=True);right(c,x,top,w," Esc 返回 ",BLUE,CARD,"esc")
    rows=[
        ("首页", ""),("C / A / G","Codex、Claude Code、Antigravity"),
        ("Shift + C / A / G","强制新开，保留原会话"),("T / O","新终端 / 打开项目目录"),
        ("↑↓ ←→  ↵", "选择并切换到会话，数字 1–9 直接跳转"),("/   R","搜索会话 / 重命名所选窗格"),
        ("Q   Esc","快速返回 / 取消输入"),("D   V","Duo 单双栏 / 看板与列表"),
        ("M   U","远控 / 账号及剩余额度"),("I","iPhone 私网接入"),("远控中 1 / 2","访问本机 / 连接服务器"),
        ("V   B   Esc","看板与列表 / 只看待处理 / 取消筛选"),("Herdr 任意标签页",""),
        ("Ctrl+B → 回车","返回首页，已关闭时重新创建"),("Ctrl+B → Ctrl+G","打开或切回 Antigravity"),
        ("Ctrl+B → Shift+M / U","远控 / 账号用量"),
        ("Ctrl+B → v / -","左右分屏 / 上下分屏"),("Ctrl+B → q","分离，后台继续运行"),
        ("⌘⇧H","打开原生面板"),("Ctrl+B → ?","查看全部 Herdr 快捷键")]
    step=2 if c.h>=35 else 1
    room=max(1,(c.h-top-3)//step)
    d.guide_row=max(0,min(d.guide_row,len(rows)-room))
    for i,(a,b) in enumerate(rows[d.guide_row:d.guide_row+room]):
        y=top+2+i*step
        split=20 if w>=44 else max(9,w//2)
        c.put(x,y,fit(a,split-1),MINT if not b else BLUE,bold=True)
        c.put(x+split,y,fit(b,w-split),DIM)
    if room<len(rows):c.put(x,c.h-1,"↑↓ 滚动    Esc 返回",QUIET)

def layout(d,cols,rows):
    c=Canvas(cols,rows)
    if not d.s:
        c.put(1,1,"正在连接 Herdr…",BLUE)
    elif mobile.phone_layout(c,d):
        mobile.render(c,d)
    elif d.subpage is not None:
        if cols<34 or rows<14:
            c.put(1,1,"请拉宽窗口，Esc 返回",GOLD)
        else:d.subpage.draw(c)
    elif d.view=="dirs" and cols>=31 and rows>=13:folder_browser(c,d)
    elif d.view=="help" and cols>=31 and rows>=13:guide(c,d)
    else:dashboard(c,d)
    if d.msg and time.monotonic()<d.msg_until:
        y=max(0,c.h-2);x=max(1,(cols-150)//2)
        c.bar(x,y,cols-2*x,1,CARD)
        c.put(x+1,y,fit(d.msg,cols-2*x-2),GOLD,CARD,True)
    return c
