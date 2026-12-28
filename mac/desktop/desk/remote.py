"""Explicit, user-confirmed native remote entry points. No listeners or automatic logins."""
import getpass
import json
import os
import re
import shlex
import subprocess

from frame import hints, page
from paint import ACCENT,BG,CARD,DIM,FILL,HERE,INK,ON,QUIET,SEL,fold
from phone_page import standing
from runtime import BASE,ROOT,DeskError,api,clean,compact,project

HERDR="/opt/homebrew/bin/herdr"

def link_status():
    # Only aggregate connection health; never open enrollment or authentication files.
    try:
        p=BASE/".config/herdr/iphone-net/status.json"
        if p.is_symlink() or p.stat().st_size>2048:return {}
        record=json.loads(p.read_text())
        if not isinstance(record,dict) or not isinstance(record.get("pid"),int) or record["pid"]<2:return {}
        os.kill(record["pid"],0)
        return record
    except (OSError,ValueError):return {}

TOOLS={"codex":"/opt/homebrew/bin/codex","claude":"/opt/homebrew/bin/claude","agy":str(BASE/".local/bin/agy")}
HOST=re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}")
ADDRESS=re.compile(r"(?:(?P<user>[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63})@)?(?P<host>[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,252}|\[[0-9A-Fa-f:]+\])(?::(?P<port>[0-9]{1,5}))?")
LABELS={"codex":"远控 · Codex","claude":"远控 · Claude","agy":"远控 · Antigravity",
        "ssh":"SSH","add":"连接 Herdr","reconnect":"重新认证","status":"检查连接"}
DESCR={
    "codex":("Codex · 前台主机","本机会成为 Codex 远控主机，权限范围不限于当前目录。","在同一账号的 ChatGPT 移动端选择 Codex 主机，按官方提示验证。","关闭方式：在新标签页按 Ctrl+C 停止前台主机。"),
    "claude":("Claude Code · 新会话","将在此项目新开远控会话，沿用 Claude 的授权策略。","在 Claude App 或 claude.ai/code 选择会话。原对话可输入 /rc。","停止方式：在对应会话关闭远控，或输入 /exit 退出。"),
    "agy":("Antigravity · 新会话","只为新建的独立 CLI 会话请求远控，不注册常驻服务。","在 Antigravity App 或移动端按官方提示登录并配对。","停止方式：输入 /remote-control off，或退出本次会话。"),
    "ssh":("临时 SSH","在独立标签页交给系统 SSH 登录，不会安装远端软件。","首次连接请先核对主机指纹。密码与密钥由 OpenSSH 处理。","断开方式：输入 exit。"),
    "add":("加入 Herdr 侧栏","使用 SSH 登录并按 Herdr 提示添加机器。保存后可自动重连。","如果远端没有兼容的 Herdr，安装或更新前会再次询问。","选择替换服务器可能中断远端任务，请查看原生确认信息。"),
    "reconnect":("重新认证","重新验证已保存的 SSH 连接。","请在新标签页按 SSH 提示完成身份验证。","不会自动安装或更新远端 Herdr。"),
    "status":("检查远端状态","对已保存的服务器执行一次连接检查。","检查不会要求输入密码，不改变远端设置。","检查完成后按回车关闭。"),
}

def destination(raw):
    m=ADDRESS.fullmatch(raw)
    if not m:raise DeskError("address")
    user=m["user"] or ""
    host=m["host"]
    port=m["port"]
    if not host.startswith("[") and (".." in host or host.endswith(".")):raise DeskError("address")
    if host.startswith("["):
        import ipaddress
        try:ipaddress.IPv6Address(host[1:-1])
        except ValueError:raise DeskError("address") from None
    if port and not 1<=int(port)<=65535:raise DeskError("address")
    principal=(user+"@" if user else "")+host
    return principal,port

def reachable(host):
    """Whether this name can be handed to ssh. A name in a file is not always one."""
    try:destination(host)
    except DeskError:return False
    return True

def aliases(path=None):
    """Read literal Host aliases, never HostName, identities, Match exec or credentials."""
    result=[]
    try:
        with (path or BASE/".ssh/config").open(errors="replace") as f:
            for line in f:
                if not re.match(r"^\s*host(?:\s|=)",line,re.I):continue
                try:parts=shlex.split(re.sub(r"^\s*host\s*=?\s*","",line,flags=re.I),comments=True)
                except ValueError:continue
                for h in parts:
                    if HOST.fullmatch(h) and h not in result and reachable(h):result.append(h)
    except OSError:pass
    return result

def saved():
    try:
        r=subprocess.run([HERDR,"machine","list","--json"],capture_output=True,text=True,timeout=1)
        values=json.loads(r.stdout)
        if isinstance(values,dict):values=values.get("machines",[])
        out=[]
        for v in values:
            if not isinstance(v,dict):continue
            key=v.get("id") or v.get("machine_id") or v.get("label")
            if isinstance(key,str) and HOST.fullmatch(key):
                out.append((key,clean(v.get("label") or key)))
        return out
    except (OSError,subprocess.SubprocessError,ValueError):return []

def command(action,target=""):
    if action=="codex":return [TOOLS[action],"remote-control","--no-daemon"]
    if action=="agy":return [TOOLS[action],"--no-server","--remote-control"]
    if action=="claude":return [TOOLS[action],"--remote-control"]
    if action in ("ssh","add"):
        base,port=destination(target)
        if action=="ssh":
            base=base.replace("[","").replace("]","")
            return ["/usr/bin/ssh"]+(["-p",port] if port else [])+[base]
        dest="ssh://"+base+":"+port if port else base
        return [HERDR,"machine","add",dest]
    if action in ("status","reconnect") and HOST.fullmatch(target):
        return [HERDR,"machine",action,target]
    raise DeskError("address")

def start_tab(action,target,directory):
    # Only called after a user explicitly confirms the reviewed action with Enter.
    command(action,target)
    title=LABELS[action]+(" · "+target if target else "")
    created=api("tab.create",label=title[:60],cwd=project(directory),workspace_id=directory["workspace_id"],
                focus=True,env={"HDESK_BOOT":"link","ZDOTDIR":str(ROOT),
                                "HDESK_ACTION":action,"HDESK_TARGET":target or ""})
    return created["root_pane"]["pane_id"]

def run_link():
    """Run an allowlisted tool as an interactive child. No capture, forwarding, or stored output."""
    if os.environ.get("HERDR_ENV")!="1" or not os.isatty(0):raise SystemExit(1)
    action=os.environ.pop("HDESK_ACTION","")
    target=os.environ.pop("HDESK_TARGET","")
    args=command(action,target)
    if action in ("codex","claude","agy"):
        os.execv(args[0],args)
    # Utility commands and SSH authentication stay visible until the user returns.
    try:
        proc=subprocess.Popen(args)
        while True:
            try:code=proc.wait();break
            except KeyboardInterrupt:continue
        print("\n"+("操作完成" if code==0 else f"连接结束，退出码 {code}"))
    except FileNotFoundError:print("未找到本机客户端")
    try:input("按回车关闭此标签页 ")
    except (EOFError,KeyboardInterrupt):pass

def mac_info():
    loaded=None;name=""
    try:
        r=subprocess.run(["/bin/launchctl","print","system/com.openssh.sshd"],capture_output=True,timeout=1,text=True)
        if r.returncode==0:loaded=True
        elif "could not find service" in r.stderr.lower():loaded=False
        name=subprocess.run(["/usr/sbin/scutil","--get","LocalHostName"],capture_output=True,text=True,timeout=1).stdout.strip()
    except (OSError,subprocess.SubprocessError):pass
    user=getpass.getuser()
    return loaded,((user+"@"+name+".local") if HOST.fullmatch(name) and HOST.fullmatch(user) else "")

def wrap(s,count):return fold(s,count)

KEYS={"esc","in","out","up","down","y","Y","confirm","existing","e","enter","s","tab","left","right",
      "1","2","c","a","g","h","+"}

class Remote:
    def __init__(self,desk):
        self.d=desk
        self.direction=0
        self.stage="menu"
        # The page that was asked first may be closed when the answer comes, so the home keeps it.
        desk.hands.ask("hosts",lambda:(aliases(),saved()),then=self.found,failed=lambda _:None,limit=3)
        self.line=self.off=self.scroll=0
        self.target=self.kind=self.edit=""
        self.info=None
        self.choice=""
        self.target_ref=None

    @property
    def hosts(self):return self.d.hosts[0]
    @property
    def registry(self):return self.d.hosts[1]
    def found(self,result):
        self.d.hosts=result
        self.d.dirty=True

    def options(self):
        if self.stage=="target":
            return ([("status","检查连接","只读检查保存的远端 Herdr"),("reconnect","重新认证","使用现有机器设置")] if self.choice=="saved" else
                    [("ssh","临时 SSH","打开独立终端，按原有 SSH 配置登录"),("add","加入 Herdr 侧栏","保存后可在两台机器间切换")])
        if self.direction:
            return ([("manual","输入地址","SSH 别名、主机名或 user@host:端口")]+
                    [("id:"+key,label,"已添加到 Herdr") for key,label in self.registry]+
                    [("host:"+h,h,"SSH 配置") for h in self.hosts])
        return [
            ("codex","Codex","在 ChatGPT 手机 App 里使用"),
            ("claude","Claude Code","在 Claude App 或网页里使用"),
            ("agy","Antigravity","在 Antigravity App 里使用"),
            ("local","整个 Herdr","用 iPhone 上的 Herdr Link，"+standing(self.d.link,self.d.connection).long),
            ("sshd","系统 SSH","从另一台电脑登录这台 Mac"),
        ]

    def back(self):
        if self.stage=="menu":self.d.clear()
        elif self.stage=="confirm" and self.direction:self.stage="target"
        else:self.stage="menu";self.line=self.off=0
        self.scroll=0
    def direction_to(self,direction):
        self.direction=direction
        self.line=self.scroll=self.off=0
        self.stage="menu";self.edit=self.target=self.kind=""
    def set_host(self,key,mode):
        self.choice=mode;self.target=key
        self.stage="target";self.line=self.off=0
    def choose(self,key):
        if key=="local":self.d.show("phone")
        elif key=="sshd":
            self.info=None;self.stage="local";self.scroll=0
            self.d.hands.ask("sshd",mac_info,then=self.told,failed=self.d.failed,limit=4,label="正在读取")
        elif key=="manual":self.edit="";self.stage="manual"
        elif key.startswith("host:"):self.set_host(key[5:],"alias")
        elif key.startswith("id:"):self.set_host(key[3:],"saved")
        elif key in DESCR:
            try:command(key,self.target)
            except DeskError:self.d.notify("这个地址不能用于 SSH，请检查 SSH 配置");return
            self.kind=key
            self.target_ref=self.d.context()
            self.stage="confirm"
            self.scroll=0
    def existing(self):
        """A session of this kind in the folder that this page names, wherever the user went meanwhile."""
        ref=self.target_ref
        return next((p for p in self.d.rows if p["kind"]==self.kind and p["workspace_id"]==ref.get("workspace_id")
                     and project(p)==project(ref)),None)
    def where(self):
        """The machine or the folder in which something is started, exactly as it is."""
        return self.target if self.direction else compact(project(self.target_ref))
    def told(self,info):
        if self.stage=="local":self.info=info
        self.d.dirty=True
    def consent(self):
        """What Y would start. None on every page that starts nothing."""
        if self.stage!="confirm" or not self.target_ref:return None
        return ("remote",self.direction,self.kind,self.target,self.target_ref.get("terminal_id"),project(self.target_ref))
    def handle(self,key):
        if self.stage!="manual" and key not in KEYS and not key.startswith("rc:"):return False
        if key=="esc":return self.back()
        if self.stage=="manual":
            if key=="enter" or key=="continue":
                try:destination(self.edit)
                except DeskError:self.d.notify("仅输入主机别名或 user@host:端口，请勿输入密码");return
                self.set_host(self.edit,"manual");self.d.msg="";return
            if key=="back":self.edit=self.edit[:-1]
            elif key=="clearline":self.edit=""
            elif len(key)==1 and key.isprintable():self.edit=(self.edit+key)[:276]
            return
        if key in ("in","out"):
            return self.direction_to(int(key=="out"))
        if self.stage in ("confirm","local"):
            if key=="up":self.scroll=max(0,self.scroll-1)
            if key=="down":self.scroll+=1
            if key in ("y","Y","confirm") and self.stage=="confirm" and self.d.decide():
                if not any(p.get("terminal_id")==self.target_ref.get("terminal_id") for p in self.d.s["panes"]):
                    self.d.notify("原项目窗格已关闭，请重新选择");self.back();return
                self.d.begin("正在打开新标签页",start_tab,self.kind,self.target,self.target_ref)
            if self.stage=="confirm" and self.kind in ("claude","agy") and key in ("existing","e"):
                p=self.existing()
                if p:self.d.choose(p["pane_id"])
            return
        if key in ("tab","left","right","1","2") and self.stage=="menu":
            return self.direction_to({"1":0,"2":1,"left":0,"right":1}.get(key,1-self.direction))
        opts=self.options()
        if key=="up":self.line=(self.line-1)%len(opts)
        elif key=="down":self.line=(self.line+1)%len(opts)
        elif key=="enter":self.choose(opts[self.line][0])
        elif key.startswith("rc:"):self.choose(key[3:])
        elif not self.direction and self.stage=="menu" and key in ("c","a","g","h","s"):
            self.choose(dict(c="codex",a="claude",g="agy",h="local",s="sshd")[key])
        elif self.direction and key=="+" and self.stage=="menu":self.choose("manual")

    def draw(self,c):
        x,y,w=page(c,self.d,"远程控制","登录、配对和密码都由官方客户端处理")
        at=x
        for i,(name,act) in enumerate((("访问这台 Mac","in"),("连接服务器","out"))):
            on=self.direction==i
            end=c.put(at,y,str(i+1),INK,bold=True)
            end=c.put(end+1,y,name,INK if on else DIM,bold=on,under=on)
            c.hit(at,y,end-at,1,act)
            at=end+4
        y+=2
        if self.stage=="manual":return self.draw_address(c,x,y,w)
        if self.stage in ("confirm","local"):return self.draw_detail(c,x,y,w)
        c.put(x,y,clean(self.target) if self.stage=="target" else "选一个服务器" if self.direction
              else "从手机或另一台电脑使用这台 Mac",DIM,n=w)
        y+=2
        opts=self.options()
        room=max(1,c.h-y-(3 if c.h>=24 else 2))
        step=3 if room>=len(opts)*3 else 2 if room>=len(opts)*2 and w<76 else 1
        cap=max(1,room//step)
        self.off=max(0,min(self.line,len(opts)-cap,max(self.off,self.line-cap+1)))
        for i,(key,label,desc) in enumerate(opts[self.off:self.off+cap],self.off):
            row=y+(i-self.off)*step
            on=self.line==i
            bg=SEL if on else BG
            tall=min(step,2)
            c.hit(x,row,w,tall,"rc:"+key)
            if on:c.soft(x,row,w)
            c.put(x+1,row,HERE if on else " ",ACCENT,bg,True)
            badge={"codex":"C","claude":"A","agy":"G","local":"H","sshd":"S","manual":"+"}.get(key," ")
            c.put(x+3,row,badge,INK,bg,True)
            c.put(x+6,row,label,INK,bg,True,n=w-8 if tall==2 or w<56 else 22)
            if tall==2:c.put(x+6,row+1,desc,DIM,n=w-8)
            elif w>=56:c.put(x+30,row,desc,DIM,bg,n=w-32)
        hints(c,self.d,x,w,[("↑↓","选择","down"),("↵","查看","enter"),("← →","切换方向","tab")])

    def draw_address(self,c,x,y,w):
        c.put(x,y,"服务器地址",INK,bold=True)
        c.soft(x,y+2,w,CARD)
        end=c.put(x+1,y+2,self.edit,INK,CARD,n=w-4,middle=True)
        if not self.edit:c.put(x+2,y+2,"主机名，或 user@host:端口",QUIET,CARD)
        c.cursor=(end,y+2)
        c.put(x,y+4,"不要写密码或私钥。下一步选择连接方式。",DIM,n=w)
        hints(c,self.d,x,w,[("↵","选择连接方式","continue"),("Esc","返回","esc")])

    def draw_detail(self,c,x,y,w):
        """What will happen, in full, before anything is started."""
        extra=[]
        if self.stage=="local":
            loaded,hostname=self.info or (None,"")
            title="系统 SSH"
            lines=[("正在读取 SSH 服务的状态。" if self.info is None else
                    {True:"SSH 服务已经打开。",False:"SSH 服务没有打开。",None:"读不到 SSH 服务的状态。"}[loaded],INK),
                   ("开关在 系统设置，通用，共享，远程登录。只在可信的网络里打开，并限制可以登录的用户。",DIM),
                   ("在另一台电脑上运行：",DIM),
                   ("ssh -t "+(hostname or "用户@主机")+" /opt/homebrew/bin/herdr",INK),
                   (".local 地址只在同一个局域网里有效。从远端可以操作整个终端。",DIM)]
            main=None
        else:
            title,*parts=DESCR[self.kind]
            lines=[(m,DIM) for m in parts]
            if self.kind=="agy":lines.append(("已经打开的会话可以直接输入 /remote-control。",DIM))
            if self.kind=="codex":lines.append(("这是 Codex 的实验功能，完整访问这台 Mac 需要账号授权。",DIM))
            lines.append(("会运行：",DIM))
            lines.append((clean(" ".join(command(self.kind,self.target))),INK))
            main=("Y","确认，在新标签页里打开","confirm")
            if self.kind in ("claude","agy") and self.existing():
                extra=[("E","回到已有的会话","existing")]
        c.put(x,y,title,INK,bold=True,n=w)
        y+=2
        if self.stage=="confirm":
            # Where it happens stays on the page while the rest is read, and with the button.
            most=c.h-y-(6 if c.h>=24 else 4)
            used=c.spell(x,y,w,self.where(),"target",most=most)
            if used>most:
                c.put(x,y,"窗口再大一些才能确认",DIM,n=w)
                return
            c.need=dict(target=self.where())
            y+=used+(c.h>=30)
        rows=[]
        for text,fg in lines:
            hang="   " if text[:3] in ("1  ","2  ","3  ") else ""
            rows+=[((hang if i else "")+part,fg) for i,part in enumerate(fold(text,w-len(hang)))]
            if c.h>=30:rows.append(("",DIM))
        room=max(1,c.h-y-(5 if c.h>=24 else 3))
        self.scroll=max(0,min(self.scroll,len(rows)-room))
        for i,(text,fg) in enumerate(rows[self.scroll:self.scroll+room]):c.put(x,y+i,text,fg,n=w)
        y+=min(room,len(rows))+(1 if c.h>=24 else 0)
        read=self.scroll+room>=len(rows)
        end=x
        if not main:pass
        elif self.stage!="confirm" or read:
            end=c.button(x,y,f" {main[0]} {main[1]} ",main[2],ON,FILL,soft=True)
            c.wants=self.consent()
        else:end=c.key(x,y,"↓","看完再确认","down")
        for key,text,act in extra:end=c.key(end+3,y,key,text,act)
        if len(rows)>room:hints(c,self.d,x,w,[("↑↓","看其余内容","down"),("Esc","返回","esc")])
        elif self.d.msg:hints(c,self.d,x,w,[])

if __name__=="__main__":run_link()
