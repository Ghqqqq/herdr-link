"""Metadata-only usage view. Actual changes go through the native SwitcherCore bridge."""
import datetime as dt
import json
import math
import os
from pathlib import Path
import subprocess
import time
from uuid import UUID

from paint import INK, BG, CARD, BLUE, DIM, GOLD, LILAC, PEACH, MINT, SEL, RULE, QUIET, fit, width
from runtime import ROOT, BASE, clean
from remote import wrap

SUPPORT=BASE/"Library/Application Support/Codex Account Switcher"
PROVIDERS=("codex","antigravity")
NAMES=("Codex","Antigravity")
PLANS={"pro":"Pro","promax":"Pro Max","pro_max":"Pro Max","business_premium":"Business Premium","plus":"Plus","business":"Business","free":"Free"}
WEEK_ONLY={"pro","promax","pro_max","business_premium"}

def weekly_only(row):
    return (row.get("provider")=="codex" and row.get("plan") in WEEK_ONLY and
            number(row["usage"].get("remainingPercent")) is not None and
            not row.get("short_expired") and number(row["usage"].get("fiveHourRemainingPercent")) is None)

def presented(row,now):
    # Keep the original cache intact. A reset or a subscription can come due between reads.
    if row.get("plan_until") and now>=row["plan_until"]:row=dict(row,plan="")
    usage=row["usage"]
    week=stamp(usage.get("resetsAt"))
    short=stamp(usage.get("fiveHourResetsAt"))
    if week and week<=now or short and short<=now:
        usage=usage.copy()
        if week and week<=now:usage.pop("remainingPercent",None)
        expired=bool(short and short<=now and number(usage.get("fiveHourRemainingPercent")) is not None)
        if expired:usage.pop("fiveHourRemainingPercent")
        row=dict(row,usage=usage,short_expired=expired)
    return row

def reset_text(value,compact=False):
    n=stamp(value)
    if not n:return "待同步"
    if n<=time.time():return "待更新"
    return dt.datetime.fromtimestamp(n).strftime("%m/%d" if compact else "%m/%d %H:%M")

def provider_plan(q):
    return PLANS.get(q.get("plan"),"")

def read_file(path,default):
    try:
        if path.is_symlink() or path.stat().st_size>4194304:return default
        with path.open(encoding="utf-8") as f:return json.load(f)
    except (OSError,ValueError):return default

def number(x):
    if isinstance(x,(float,int)) and not isinstance(x,bool) and math.isfinite(x):
        return int(round(max(0,min(100,x))))
    return None

def stamp(value):
    """Seconds since 1970, or 0. Milliseconds are understood, anything outside this century is not a time."""
    try:
        if isinstance(value,str):value=dt.datetime.fromisoformat(value.replace("Z","+00:00")).timestamp()
        if isinstance(value,(float,int)) and not isinstance(value,bool) and math.isfinite(value):
            if value>1e11:value/=1000
            if 946684800<=value<4102444800:return float(value)
    except (TypeError,ValueError,OSError,OverflowError):pass
    return 0

def shortdate(value):
    ts=stamp(value)
    if not ts:return "未提供"
    try:return dt.datetime.fromtimestamp(ts).strftime("%m/%d %H:%M")
    except (ValueError,OverflowError,OSError):return "未提供"

def age(ts):
    if not ts:return "无时间记录"
    mins=max(0,int((time.time()-ts)//60))
    if mins==0:return "刚刚更新"
    if mins<60:return str(mins)+" 分钟前"
    if mins<1440:return str(mins//60)+" 小时前"
    return str(mins//1440)+" 天前"

def identity(value):
    try:return str(UUID(str(value)))
    except (AttributeError,ValueError):return ""

def alias(row):
    name=clean(row.get("displayName") or row.get("email") or "未命名")
    if "@" in name:name=name.split("@")[0][:2]+"•••"
    return name[:52]

def windows(item):
    obj=item["usage"]
    def group(obj,label):
        return [(label,number(obj.get("remainingPercent")),obj.get("resetsAt")),
                ("5 小时",number(obj.get("fiveHourRemainingPercent")),obj.get("fiveHourResetsAt"))]
    if item["provider"]=="codex":
        data=group(obj,"每周")
        return data[:1] if weekly_only(item) else data
    out=group(obj,clean(obj.get("primaryGroupName") or "主额度"))
    for x in obj["secondaryGroups"] if isinstance(obj.get("secondaryGroups"),list) else []:
        if isinstance(x,dict):out.extend(group(x,clean(x.get("name") or "模型组")))
    return out

class Manager:
    def __init__(self,base=SUPPORT):
        self.base=Path(base)
        self.cache_sig=None;self.rows=[];self.error=""
        self.worker=None;self.note="";self.next=0;self.target=None;self.target_kind="codex"
        self.reload()
    def reload(self,force=False):
        now=time.monotonic()
        if now<self.next and not force:return
        self.next=now+2
        a,b=(self.base/"accounts.json",self.base/"usage-cache.json")
        def signature(f):
            try:return f.stat().st_mtime_ns
            except OSError:return None
        subs=self.base/"subscription-cache.json"
        sig=(signature(a),signature(b),signature(subs))
        if not force and self.cache_sig==sig:return
        self.cache_sig=sig
        info=read_file(a,{})
        cache=read_file(b,{})
        if not isinstance(cache,dict):cache={}
        entries={}
        for e in cache["entries"] if isinstance(cache.get("entries"),list) else []:
            if isinstance(e,dict) and identity(e.get("profileID")):
                k=identity(e["profileID"])
                if k not in entries or stamp(e.get("fetchedAt"))>=stamp(entries[k].get("fetchedAt")):
                    entries[k]=e
        if not isinstance(info,dict) or not isinstance(info.get("accounts"),list):
            self.error="没有读取到 Codex Account Switcher 的账号清单"
            self.rows=[];return
        by_profile={}
        subscriptions=read_file(subs,[])
        for sub in subscriptions if isinstance(subscriptions,list) else []:
            if not isinstance(sub,dict) or not isinstance(sub.get("value"),dict):continue
            k=identity(sub.get("profileID"))
            val=sub["value"]
            if not k or val.get("isActive") is False:continue
            end=stamp(val.get("activeUntil"))
            fetched=stamp(val.get("fetchedAt"))
            until=min(filter(None,(end,fetched+2*86400 if fetched else 0)),default=0)
            if until and until<=time.time():continue
            by_profile[k]=(str(val.get("planType") or "").lower(),sub.get("accountID"),until)
        rows=[]
        for r in info["accounts"]:
            if not isinstance(r,dict):continue
            key=identity(r.get("id"))
            kind=r.get("provider","codex")
            if not key or kind not in PROVIDERS:continue
            which="activeAccountID" if kind=="codex" else "activeAntigravityAccountID"
            item=entries.get(key,{})
            usage=item.get("usage")
            plan,native,until=by_profile.get(key,("",None,0))
            if (native and r.get("accountID") and native!=r.get("accountID")) or kind!="codex":plan=""
            rows.append(dict(key=key,provider=kind,plan=plan,plan_until=until,name=alias(r),active=key==identity(info.get(which)),
                             fetched=stamp(item.get("fetchedAt")),usage=usage if isinstance(usage,dict) else {}))
        self.error=""
        self.rows=rows

    def items(self,kind):
        now=time.time()
        return [presented(r,now) for r in self.rows if r["provider"]==kind]
    def current(self,kind="codex"):return next((p for p in self.items(kind) if p["active"]),None)
    def summary(self):
        a=self.current()
        if not a:return "U 账号"
        left=number(a["usage"].get("remainingPercent"))
        when=stamp(a["usage"].get("resetsAt"))
        if when and time.time()>=when:return "U 账号 · 额度待更新"
        if left is None:return "U Codex 账号"
        caution="旧值 " if not a["fetched"] or time.time()-a["fetched"]>900 else ""
        return "U 账号 · 每周剩余 "+caution+str(left)+"%"

    def poll(self):
        self.reload()
        if self.worker is None:return
        code=self.worker.poll()
        if code is None:return
        self.worker=None
        self.reload(True)
        self.note={0:("切换成功。请在新终端中启动 Codex。" if self.target_kind=="codex" else "Antigravity 登录已更新。请点 G 旁的 + 新开会话。"),10:"已取消，登录未更改。",20:"未找到账号管理器。",
              21:"账号清单已变化，请核对目标后重试。",22:"应用繁忙或未能正常退出。",23:"登录身份校验未通过，请到管理器检查。",
              24:"登录已更改，请手动打开桌面端。",25:"校验失败，已请求恢复，请检查管理器。",
              26:"登录已更改，请手动打开账号管理器。"}.get(code,"切换未完成，请检查管理器。")
        if code==0 and (self.current(self.target_kind) or {}).get("key")!=self.target:self.note="请在管理器核对登录状态。"

    def begin(self,expected,target,kind="codex"):
        if self.worker is not None:return
        self.reload(True)
        if kind not in PROVIDERS or (self.current(kind) or {}).get("key")!=expected or not expected or target==expected or not any(t["key"]==target for t in self.items(kind)):
            self.note="账号清单已变化，请重新选择。";return
        self.target=target;self.target_kind=kind
        self.note=""
        try:
            proc=subprocess.Popen([str(ROOT/"AccountBridge")],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                cwd=str(BASE),start_new_session=True,env={"PATH":"/usr/bin:/bin:/usr/sbin:/sbin","HOME":str(BASE),"LANG":"en_US.UTF-8"})
            proc.stdin.write(json.dumps({"current":expected,"target":target,"provider":kind}).encode())
            proc.stdin.close()
            self.worker=proc
        except OSError:self.note="无法启动切换程序，请检查安装。"

def home_usage(c,m,x,y,w):
    rows=m.items("codex")
    if not rows or w<60:return False
    c.put(x,y,"周剩余额度",DIM)
    cap=max(1,min(4,(w-24)//22))
    shown=rows[:cap]
    if m.current() and m.current() not in shown:shown[-1]=m.current()
    block=(w-23)//len(shown)
    for ix,user in enumerate(shown):
        at=x+12+ix*block
        available=number(user["usage"].get("remainingPercent"))
        when=stamp(user["usage"].get("resetsAt"))
        old=not user["fetched"] or time.time()-user["fetched"]>900 or (when and when<time.time())
        text=pct(available) if not old else "待更新"
        who=("● " if user["active"] else "○ ")+"账号 "+str(rows.index(user)+1)
        c.put(at,y,who,MINT if user["active"] else DIM)
        c.put(at+10,y,text,INK if not old else QUIET,bold=True)
        if block>=24 and not old:meter(c,at+17,y,block-20,available)
        c.hit(at,y,block-1,1,"usage:"+user["key"])
    c.button(x+w-10,y," U 全部 › ","accounts",MINT,CARD)
    return True

def pct(value):
    return "未提供" if value is None else str(value)+"%"

def meter(c,x,y,w,left,bg=BG):
    if w<3 or left is None:return
    n=round(w*left/100)
    color=PEACH if left<=15 else GOLD if left<=35 else MINT
    c.put(x,y,"━"*n,color,bg)
    c.put(x+n,y,"━"*(w-n),QUIET if bg==SEL else RULE,bg)

def tag(row):
    return row["name"]+" · "+row["key"][:4].upper()

class Accounts:
    def __init__(self,manager,desk):
        self.m=manager;self.d=desk
        self.m.reload(True);self.kind=0;self.selected="";self.off=0
        self.confirm=None;self.scroll=0
        self.select_active()
    def items(self):return self.m.items(PROVIDERS[self.kind])
    def select_active(self):
        rows=self.items()
        if not rows:self.selected="";return
        self.selected=next((r["key"] for r in rows if r["active"]),rows[0]["key"])
    def chosen(self):
        return next((row for row in self.items() if row["key"]==self.selected),None)
    def handle(self,k):
        self.d.dirty=True
        if k=="esc":
            if self.confirm:self.confirm=None
            else:self.d.clear()
            return
        if self.confirm:
            if k in ("enter","local_prompt"):
                old,selected,_=self.confirm
                self.confirm=None
                self.m.begin(old,selected)
            return
        if k in ("1","2","left","right","tab"):
            self.kind={"1":0,"2":1,"left":0,"right":1}.get(k,1-self.kind)
            self.off=self.scroll=0;self.select_active();return
        if k in ("f","refresh"):
            self.m.reload(True);self.m.note=""
            self.d.notify("已重读账号管理器的本地缓存",2);return
        if k in ("pageup","pagedown"):
            self.scroll=max(0,self.scroll+(-1 if k=="pageup" else 1));return
        if k in ("up","down") and self.items():
            keys=[e["key"] for e in self.items()]
            i=keys.index(self.selected) if self.selected in keys else 0
            self.selected=keys[(i+(-1 if k=="up" else 1))%len(keys)]
            self.scroll=0;return
        if k.startswith("pick:"):
            self.selected=k[5:];self.scroll=0;return
        if k.startswith("activate:"):
            self.selected=k[9:];k="switch"
        if k in ("enter","switch","s"):
            kind=PROVIDERS[self.kind]
            a=self.m.current(kind);b=self.chosen()
            if self.m.worker:self.d.notify("请在 Mac 上完成本地确认");return
            if not a or not b:self.d.notify("请先在管理器中确认当前登录");return
            if a["key"]==b["key"]:self.d.notify("当前已经是这个账号");return
            if kind=="antigravity":
                self.m.begin(a["key"],b["key"],kind)
            else:
                self.confirm=(a["key"],b["key"],tag(b))
    def draw(self,c):
        x=max(1,(c.w-112)//2);w=c.w-2*x
        y=2 if c.h>=31 else 1 if c.h>=20 else 0
        tall=c.h>=29 and w>=65
        c.put(x,y,"账号与用量",INK,bold=True)
        if tall:c.put(x+14,y,"/  Codex Account Switcher",DIM)
        c.button(x+w-10,y," Esc 返回 ","esc",DIM,CARD)
        y+=2
        for i,(name,tone) in enumerate(zip(NAMES,(MINT,LILAC))):
            area=(w-1)//2
            a=x+i*(area+1);bg=SEL if self.kind==i else CARD
            label=f"{i+1}  {name}"+("  "+str(len(self.m.items(PROVIDERS[i]))) if area>18 else "")
            c.bar(a,y,area,1,bg,str(i+1))
            c.put(a+max(0,(area-width(label))//2),y,fit(label,area),tone if i==self.kind else DIM,bg,True)
        y+=2
        if self.confirm:
            c.put(x,y,"切换 Codex 默认登录",GOLD,bold=True)
            y+=1
            text="目标  "+self.confirm[2]+"。桌面端和账号管理器可能重新启动，请先保存工作。"
            for ln in wrap(text,w):
                if y<c.h-4:c.put(x,y,ln,INK,n=w);y+=1
            if y<c.h-5:c.put(x,y+1,fit("下一步由本机 macOS 对话框确认。已运行的 CLI 需重开。",w),DIM)
            c.button(x,min(c.h-3,y+3)," ↵ 在 Mac 上确认 ","local_prompt",BG,GOLD)
            return
        rows=self.items()
        if not rows:
            c.put(x,y,fit(self.m.error or "该分组暂无账号。",w),DIM)
            return
        cur=next((r for r in rows if r["key"]==self.selected),None)
        if not cur:
            cur=next((r for r in rows if r["active"]),rows[0])
            self.selected=cur["key"]
        base=["每周","主额度"][self.kind]
        compact_week=self.kind==0 and all(weekly_only(row) for row in rows)
        has_short=any(row.get("short_expired") or number(row["usage"].get("fiveHourRemainingPercent")) is not None for row in rows)
        variant="周额度重置" if compact_week else ("5 小时剩余" if has_short else "重置时间")
        wide=w>=76
        leftcol=min(26,w//4)
        if wide:
            head=[(x+2,"账号"),(x+leftcol+3,base+"剩余"),(x+int(w*.57),variant),
                  (x+int(w*.76),"更新"),(x+w-8,"操作")]
            for a,label in head:c.put(a,y,label,DIM)
        else:c.put(x,y,fit("账号   /   "+base+"剩余    "+variant,w),DIM)
        y+=1;c.put(x,y,"─"*w,RULE);y+=1
        room=max(1,c.h-y-(12 if tall else 8))
        step=2 if room>=2*len(rows) or not wide else 1
        if tall and room>=3*len(rows):step=3
        if c.h<18:step=1
        cap=max(1,room//step)
        idx=rows.index(cur)
        self.off=max(0,min(idx,len(rows)-cap,max(self.off,idx-cap+1)))
        for i,obj in enumerate(rows[self.off:self.off+cap],self.off):
            pos=y+(i-self.off)*step
            bg=SEL if cur==obj else BG
            c.bar(x,pos,w,step,bg,"pick:"+obj["key"])
            if cur==obj:
                for dy in range(step):c.put(x,pos+dy,"▌",MINT,bg)
            if step==3:pos+=1
            color=MINT if obj["active"] else INK
            rowtitle=("● " if obj["active"] else "  ")+str(i+1)+"  "+tag(obj)
            c.put(x+1,pos,fit(rowtitle,leftcol+1 if wide else w-17,True),color,bg,True)
            weekly=number(obj["usage"].get("remainingPercent"));short=number(obj["usage"].get("fiveHourRemainingPercent"))
            reset=obj["usage"].get("resetsAt")
            expired=bool(stamp(reset) and stamp(reset)<=time.time())
            primary="待更新" if expired else pct(weekly) if weekly is not None else "待同步"
            if not has_short:extra=reset_text(reset,not wide)
            elif obj.get("short_expired"):extra="待更新"
            elif short is None:extra="仅周额度" if weekly_only(obj) else "—"
            else:extra=pct(short)
            if wide:
                a=x+leftcol+3
                c.put(a,pos,primary,color,bg,bold=True)
                if not expired:meter(c,a+7,pos,int(w*.57)-leftcol-12,weekly,bg)
                c.put(x+int(w*.57),pos,extra,INK if extra!="—" else DIM,bg)
                c.put(x+int(w*.76),pos,fit(age(obj["fetched"]),w-int(w*.76)-10),DIM,bg)
                if obj["active"]:c.put(x+w-8,pos,"当前",MINT,bg,True)
                else:c.button(x+w-9,pos," 切换 ","activate:"+obj["key"],BG,LILAC if self.kind else BLUE)
            else:
                c.put(x+w-16,pos,fit(primary,6),color,bg)
                c.put(x+w-8,pos,fit(extra,8),DIM,bg)
            if step==2 and obj["active"]:c.put(x+3,pos+1,"当前账号",MINT,bg)
        y+=min(cap,len(rows))*step
        if c.h>=19:y+=1
        if tall:
            c.put(x,y,"─"*w,RULE)
            y+=2
            c.put(x,y,fit("额度明细   /   "+tag(cur)+("   ·   当前账号" if cur["active"] else ""),w-18),MINT,bold=True)
            if not cur["active"] and not wide:
                c.button(x+w-14,y," ↵ 切换账号 ","switch",BG,MINT)
            y+=2
        info=[]
        if weekly_only(cur):
            info.extend(wrap((provider_plan(cur) or "Codex")+"  ·  仅周额度，不另设 5 小时上限。",w))
        elif provider_plan(cur):info.append(provider_plan(cur))
        for label,remain,when in windows(cur):
            used=pct(None if remain is None else 100-remain)
            if stamp(when) and stamp(when)<=time.time():
                desc=label+"   已过重置点，等待更新"
            elif remain is None:
                if self.kind and label=="5 小时":continue
                desc=label+"   这次同步未返回对应额度"
            else:
                desc=label+"   已用 "+used+"  ·  剩余 "+pct(remain)
                if stamp(when):desc+="  ·  重置 "+shortdate(when)
            info.extend(wrap(desc,w))
            if tall and c.h>=36:info.append("")
        info.extend(wrap("数据来自 Codex Account Switcher   ·   "+age(cur["fetched"]),w))
        space=max(0,c.h-4-y)
        self.scroll=min(self.scroll,max(0,len(info)-space))
        for i,txt in enumerate(info[self.scroll:self.scroll+space]):c.put(x,y+i,txt,INK if i<2 else DIM,n=w)
        if self.m.worker:
            c.put(x,c.h-4,fit("正在等待本机确认或切换结果…",w),GOLD)
        elif self.m.note:c.put(x,c.h-4,fit(self.m.note,w),GOLD)
        elif cur.get("fetched") and time.time()-cur["fetched"]>900:
            c.put(x,c.h-4,fit("缓存已超过 15 分钟，请在账号管理器刷新。",w),GOLD)
        c.button(x,c.h-2," F 重读缓存 ","refresh",BLUE,CARD)
        if not tall and not cur["active"]:
            c.button(x+w-14,c.h-2," ↵ 切换账号 ","switch",BG,MINT)
        elif w>=44:c.put(x+16,c.h-2,fit("● 当前账号    ↑↓ 选择    Tab 切换服务    ↵ 切换 Codex 账号" if self.kind==0 else "● 当前账号    ↑↓ 选择    Tab 切换服务    ↵ 切换 agy 账号",w-17),DIM)
        if len(info)>space:
            yy=c.h-3
            c.button(x+w-12,yy," ↑↑ ","pageup",DIM,CARD)
            c.button(x+w-6,yy," ↓↓ ","pagedown",DIM,CARD)
