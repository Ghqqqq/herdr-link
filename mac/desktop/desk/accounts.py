"""Quota and account metadata. Actual changes go through the native SwitcherCore bridge."""
import datetime as dt
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

from frame import hints, meter, page
from paint import ACCENT, BAD, BG, DIM, FILL, HERE, INK, ON, QUIET, SEL, fold, width
from runtime import ROOT, BASE, clean

sys.path.insert(0,str(ROOT/"bridge" if (ROOT/"bridge").is_dir() else ROOT.parents[1]/"bridge"))
import usage as quotas

SUPPORT=BASE/"Library/Application Support/Codex Account Switcher"
PROVIDERS=("codex","antigravity")
NAMES=("Codex","Antigravity")
PLANS={"pro":"Pro","promax":"Pro Max","pro_max":"Pro Max","business_premium":"Business Premium","plus":"Plus","business":"Business","free":"Free"}
WEEK_ONLY={"pro","promax","pro_max","business_premium"}

LOW=15      # percent. Below this an allowance is what one has to know about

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

def resumes(due):
    return dt.datetime.fromtimestamp(due).strftime("%H:%M")+" 恢复"

def identity(value):
    try:return str(UUID(str(value)))
    except (AttributeError,ValueError):return ""

def alias(row):
    name=clean(row.get("displayName") or row.get("email") or "未命名")
    if "@" in name:name=name.split("@")[0][:2]+"•••"
    return name[:200]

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
        self.refreshing=set()
        self.worker=None;self.note="";self.next=0;self.target=None;self.target_kind="codex"
        # Nothing is read here. Files belong to the background, see Desk.read_files.
    def reload(self,force=False):
        now=time.monotonic()
        if now<self.next and not force:return
        self.next=now+2
        a,b=(self.base/"accounts.json",self.base/"usage-cache.json")
        def signature(f):
            try:return f.stat().st_mtime_ns
            except OSError:return None
        subs=self.base/"subscription-cache.json"
        sig=(signature(a),signature(b),signature(subs),signature(quotas.store()))
        if not force and self.cache_sig==sig:return
        self.cache_sig=sig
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
        for kind,key,r,active,item in quotas.profiles(self.base):
            usage=item.get("usage")
            plan,native,until=by_profile.get(key,("",None,0))
            if (native and r.get("accountID") and native!=r.get("accountID")) or kind!="codex":plan=""
            if isinstance(item.get("plan"),str) and item["plan"] in PLANS:plan,until=item["plan"],0
            name=alias(r) if r else NAMES[PROVIDERS.index(kind)]
            rows.append(dict(key=key,provider=kind,plan=plan,plan_until=until,name=name,active=active,
                             fetched=stamp(item.get("fetchedAt")),usage=usage if isinstance(usage,dict) else {}))
        self.error=""
        self.rows=rows

    def items(self,kind):
        now=time.time()
        return [presented(r,now) for r in self.rows if r["provider"]==kind]
    def current(self,kind="codex"):return next((p for p in self.items(kind) if p["active"]),None)
    def updated(self,row):
        kind="codex" if row["provider"]=="codex" else "agy"
        return "正在刷新" if row["active"] and kind in self.refreshing else age(row["fetched"])
    def weekly(self):
        rows=[]
        for i,a in enumerate(self.items("codex"),1):
            name="Codex" if a["key"]=="codex" else f"账号 {i}"
            rows.append((a,name,number(a["usage"].get("remainingPercent"))))
        a=self.current("antigravity")
        if a:
            for label,group in quotas.groups(a["usage"]):
                due=stamp(group.get("resetsAt"))
                left=None if due and due<=time.time() else number(group.get("remainingPercent"))
                if label=="Gemini" or left is not None and left<100 or self.short(a,label,left):rows.append((a,label,left))
        return rows
    def short(self,a,label,left):
        """(percent, when it starts anew) of the five hours, if they and not the week are what stops the work."""
        usage=a["usage"] if a["provider"]=="codex" else next((g for name,g in quotas.groups(a["usage"]) if name==label),{})
        n,due=number(usage.get("fiveHourRemainingPercent")),stamp(usage.get("fiveHourResetsAt"))
        if n is None or n>=LOW or due and due<=time.time() or left is not None and left<=n:return None
        return n,due
    def low(self):
        return any(a["active"] and (left is not None and left<LOW or self.short(a,label,left)) for a,label,left in self.weekly())
    def summary(self,room):
        rows=[r for r in self.weekly() if r[0]["active"]]
        if not rows:return "正在刷新" if self.refreshing else "额度"
        oldest=min(r[0]["fetched"] for r in rows)
        when="正在刷新" if self.refreshing else age(oldest)
        parts=[]
        for a,label,left in rows:
            name="Codex" if a["provider"]=="codex" else label
            hours,due=self.short(a,label,left) or (None,0)
            parts.append((name,"GPT" if name=="Claude 和 GPT" else name[0],pct(left) if left is not None else "—",hours,due))
        short=" ".join(abbr+value+(f" 5h{hours}%" if hours is not None else "") for _,abbr,value,hours,_ in parts)
        full=" ".join(name+" "+value+(f" 5 小时 {hours}%" if hours is not None else "") for name,_,value,hours,_ in parts)
        until=" ".join(name+" "+value+(f" 5 小时 {hours}%"+(f" {resumes(due)}" if due else "") if hours is not None else "")
                       for name,_,value,hours,due in parts)
        compact=short.replace("GPT","Claude/GPT")
        forms=(until+" "+when,full+" "+when,compact+" "+when,short+" "+when,short+when.replace(" ",""),full)
        if until!=full and not self.refreshing:
            timed=" ".join(abbr+value+(f" 5h{hours}%" if hours is not None else "")+
                           ("→"+resumes(due)[:5] if due else "") for _,abbr,value,hours,due in parts)
            forms=(forms[0],until,timed,*forms[1:])
        return next((s for s in forms if width(s)<=room),short)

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

def pct(value):
    return "未提供" if value is None else str(value)+"%"

def tag(row):
    if row["key"] in ("codex","agy"):return row["name"]
    return row["name"]+" · "+row["key"][:4].upper()

KEYS={"esc","enter","local_prompt","1","2","left","right","tab","f","F","refresh","pageup","pagedown","up","down","switch","s"}

class Accounts:
    def __init__(self,manager,desk):
        self.m=manager;self.d=desk
        self.d.read_files(True);self.kind=0;self.selected="";self.off=0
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
        if k not in KEYS and not k.startswith(("pick:","activate:")):return False
        if k=="esc":
            if self.confirm:self.confirm=None
            else:self.d.clear()
            return
        if self.confirm:
            if k in ("enter","local_prompt") and self.d.decide():
                old,selected,_=self.confirm
                self.confirm=None
                self.d.hands.ask("switch",self.m.begin,old,selected,PROVIDERS[self.kind],
                                 then=lambda _:self.d.read_files(True),failed=self.d.failed,limit=5)
            return
        if k in ("1","2","left","right","tab"):
            self.kind={"1":0,"2":1,"left":0,"right":1}.get(k,1-self.kind)
            self.off=self.scroll=0;self.select_active();return
        if k in ("f","F","refresh"):
            self.m.note=""
            self.d.refresh_usage(("codex","agy")[self.kind]);return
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
            if self.m.worker or self.d.hands.busy("switch"):self.d.notify("请在 Mac 上完成本地确认");return
            if not a or not b or not identity(a["key"]):self.d.notify("请先在管理器中确认当前登录");return
            if a["key"]==b["key"]:self.d.notify("当前已经是这个账号");return
            self.confirm=(a["key"],b["key"],tag(b))
    def consent(self):
        """What a confirming key would do now. None on the list, where nothing is changed."""
        return ("account",self.kind,*self.confirm) if self.confirm else None
    def draw(self,c):
        d=self.d
        x,y,w=page(c,d,"账号与用量","当前登录的用量可直接刷新")
        at=x
        for i,name in enumerate(NAMES):
            on=self.kind==i
            end=c.put(at,y,str(i+1),INK,bold=True)
            end=c.put(end+1,y,name,INK if on else DIM,bold=on,under=on)
            count=len(self.m.items(PROVIDERS[i]))
            if count:end=c.put(end+1,y,str(count),QUIET)
            c.hit(at,y,end-at,1,str(i+1))
            at=end+4
        y+=2
        if self.confirm:return self.draw_confirm(c,x,y,w)
        rows=self.items()
        if not rows:
            c.put(x,y,"正在刷新" if ("codex","agy")[self.kind] in self.m.refreshing else "这里还没有账号",DIM,n=w)
            hints(c,d,x,w,[("Tab","换服务","tab"),("F","刷新","refresh")])
            return
        cur=next((r for r in rows if r["key"]==self.selected),None)
        if not cur:
            cur=next((r for r in rows if r["active"]),rows[0])
            self.selected=cur["key"]
        wide=w>=84
        has_short=any(r.get("short_expired") or number(r["usage"].get("fiveHourRemainingPercent")) is not None for r in rows)
        # Columns from the right: action, age, reset, five hours, percent, bar.
        action=x+w-5
        aged=action-13 if wide else action
        reset=aged-13
        short=reset-9 if has_short else reset
        left=short-7
        bar=x+31 if wide else x+min(28,left-x-2)
        c.put(x+3,y,"账号",QUIET)
        c.put(left,y,("每周","主额度")[self.kind],QUIET,n=short-left-1)
        if has_short:c.put(short,y,"5 小时",QUIET)
        c.put(reset,y,"重置时间",QUIET)
        if wide:c.put(aged,y,"更新",QUIET)
        y+=1
        detail=self.details(cur,w)
        room=max(1,c.h-y-(5 if c.h>=24 else 3)-min(len(detail)+2,8 if c.h>=24 else 2))
        step=2 if room>=2*len(rows) else 1
        cap=max(1,room//step)
        idx=rows.index(cur)
        self.off=max(0,min(idx,len(rows)-cap,max(self.off,idx-cap+1)))
        for i,r in enumerate(rows[self.off:self.off+cap]):
            row=y+i*step
            on=r is cur
            bg=SEL if on else BG
            c.hit(x,row,w,1,"pick:"+r["key"])
            if on:c.soft(x,row,w)
            c.put(x+1,row,HERE if on else " ",ACCENT,bg,True)
            c.put(x+3,row,tag(r),INK if r["active"] or on else DIM,bg,r["active"],n=bar-x-5,middle=True)
            due=stamp(r["usage"].get("resetsAt"))
            old=bool(due and due<=time.time())
            week=number(r["usage"].get("remainingPercent"))
            value=None if old else week
            if wide and value is not None:
                meter(c,bar,row,left-bar-2,value)
                for k in range(bar,left-2):
                    ch,fg,_,attrs=c.cells[row][k]
                    c.cells[row][k]=(ch,QUIET if on and ch=="━" and k-bar>=round((left-bar-2)*value/100) else fg,
                                     None if bg==BG else bg,attrs)
            low=value is not None and value<15
            c.put(left,row,"待更新" if old else "待同步" if week is None else pct(week),
                  BAD if low else INK if value is not None else QUIET,bg,value is not None)
            if has_short:
                hours=number(r["usage"].get("fiveHourRemainingPercent"))
                c.put(short,row,"待更新" if r.get("short_expired") else pct(hours) if hours is not None else "不限" if weekly_only(r) else "没有返回",
                      DIM if hours is not None else QUIET,bg)
            c.put(reset,row,reset_text(r["usage"].get("resetsAt")),DIM,bg)
            if wide:c.put(aged,row,self.m.updated(r),QUIET,bg,n=12)
            if r["active"]:c.put(action,row,"当前",QUIET,bg)
            else:c.button(action,row,"切换","activate:"+r["key"],INK,bg)
        y+=min(cap,len(rows))*step+1
        foot=c.h-(4 if c.h>=24 else 2)
        room=max(0,foot-y)
        self.scroll=min(self.scroll,max(0,len(detail)-room))
        for i,(text,fg) in enumerate(detail[self.scroll:self.scroll+room]):c.put(x+3,y+i,text,fg,n=w-3)
        if len(detail)>room>0:
            c.key(x+w-13,foot,"PgUp PgDn","翻页","pagedown")
        note=("正在等 Mac 上的确认" if self.m.worker else self.m.note or
              (self.m.updated(cur) if not wide else ""))
        if note:c.put(x,foot,note,INK if self.m.worker or self.m.note else QUIET,n=w-15)
        hints(c,d,x,w,[("↑↓","选择","down"),("↵","切到这个账号","switch"),("Tab","换服务","tab"),("F","刷新","refresh")])
    def details(self,cur,w):
        out=[]
        if weekly_only(cur):out.append(((provider_plan(cur) or "Codex")+" 只有每周额度，没有 5 小时上限",DIM))
        elif provider_plan(cur):out.append((provider_plan(cur),DIM))
        for label,remain,when in windows(cur):
            if stamp(when) and stamp(when)<=time.time():
                out.append((label+"：已过重置时间，等待更新",QUIET));continue
            if remain is None:
                if self.kind and label=="5 小时":continue
                out.append((label+"：这次同步没有返回",QUIET));continue
            text=f"{label}：已用 {100-remain}%，剩余 {remain}%"
            if stamp(when):text+="，"+shortdate(when)+" 重置"
            out.append((text,INK))
        return [(line,fg) for text,fg in out for line in fold(text,w-3)]
    def draw_confirm(self,c,x,y,w):
        codex=self.kind==0
        asks=f"把 {NAMES[self.kind]} 的默认登录换成 {self.confirm[2]}？"
        y+=c.spell(x,y,w,asks,"account",bold=True)+1
        c.need=dict(account=asks)
        rows=[]
        for text in (("桌面端和账号管理器可能会重新启动，请先保存工作。",) if codex else ())+(
                     "下一步在 macOS 的对话框里确认。已经在跑的命令行会话要重开才会换账号。",):
            rows+=fold(text,w)
        for i,text in enumerate(rows):c.put(x,y+i,text,DIM)
        y+=len(rows)+(c.h>=24)
        end=c.button(x,y," ↵ 到 Mac 上确认 ","local_prompt",ON,FILL,soft=True)
        c.key(end+3,y,"Esc","取消","esc")
        if self.d.msg:hints(c,self.d,x,w,[])
        c.wants=self.consent()
