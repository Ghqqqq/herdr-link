"""Explicit, user-confirmed native remote entry points. No listeners or automatic logins."""
import getpass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from paint import BG,CARD,SEL,INK,DIM,BLUE,MINT,LILAC,GOLD,PEACH,QUIET,RULE,fit,width
from runtime import BASE,ROOT,NAMES,DeskError,api,clean,compact,project,focus,home

HERDR="/opt/homebrew/bin/herdr"
PHONE_APP=BASE/"Applications/Herdr Link.app"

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

def link_label():
    v=link_status()
    if v.get("attached"):return "iPhone 已连接"
    if v.get("enabled"):return "iPhone 已授权"
    if v.get("state")=="Running":return "iPhone 待授权"
    if v.get("state")=="NeedsLogin":return "iPhone 待登录"
    return "iPhone 接入"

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
                    if HOST.fullmatch(h) and h not in result:result.append(h)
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

def wrap(s,count):
    chunk="";out=[]
    for ch in s:
        if width(chunk+ch)>count:
            out.append(chunk);chunk=""
        chunk+=ch
    if chunk:out.append(chunk)
    return out

class Remote:
    def __init__(self,desk):
        self.d=desk
        self.direction=0
        self.stage="menu"
        self.hosts=aliases()
        self.registry=saved()
        self.line=self.off=self.scroll=0
        self.target=self.kind=self.edit=""
        self.info=None
        self.choice=""
        self.target_ref=None

    def options(self):
        if self.stage=="target":
            return ([("status","检查连接","只读检查保存的远端 Herdr"),("reconnect","重新认证","使用现有机器设置")] if self.choice=="saved" else
                    [("ssh","临时 SSH","打开独立终端，按原有 SSH 配置登录"),("add","加入 Herdr 侧栏","保存后可在两台机器间切换")])
        if self.direction:
            return ([("manual","输入地址","SSH 别名、主机名或 user@host:端口")]+
                    [("id:"+key,label,"已添加到 Herdr") for key,label in self.registry]+
                    [("host:"+h,h,"SSH 配置") for h in self.hosts])
        return [
            ("codex","Codex","ChatGPT 移动端 · 前台主机"),
            ("claude","Claude Code","Claude App / 网页 · 新会话"),
            ("agy","Antigravity","Antigravity App / 手机 · 交互会话"),
            ("local","接入整个 Herdr","Herdr Link  ·  "+link_label()+"  ·  Wi-Fi / 蜂窝网络"),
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
        if key=="local":
            self.info=None;self.stage="local";self.scroll=0
        elif key=="manual":self.edit="";self.stage="manual"
        elif key.startswith("host:"):self.set_host(key[5:],"alias")
        elif key.startswith("id:"):self.set_host(key[3:],"saved")
        elif key in DESCR:
            self.kind=key
            self.target_ref=self.d.ref().copy()
            self.stage="confirm"
            self.scroll=0
    def handle(self,key):
        self.d.dirty=True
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
            if key in ("y","Y","confirm") and self.stage=="confirm":
                if not self.target_ref:return
                if not any(p["terminal_id"]==self.target_ref["terminal_id"] for p in self.d.s["panes"]):
                    self.d.notify("原项目窗格已关闭，请重新选择");self.back();return
                pid=start_tab(self.kind,self.target,self.target_ref)
                self.d.switch(pid)
            if self.stage=="confirm" and self.kind in ("claude","agy") and key in ("existing","e"):
                p=next((p for p in self.d.in_project(self.kind)),None)
                if p:self.d.choose(p["pane_id"])
            if self.stage=="local" and key in ("link_app","f","enter"):
                if PHONE_APP.exists():
                    subprocess.Popen(["/usr/bin/open",str(PHONE_APP)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
                    self.d.notify("已请求在 Mac 上显示 Herdr Link",2)
                else:self.d.notify("请先在本机安装 Herdr Link")
            if self.stage=="local" and key in ("ssh_info","s"):
                self.info=mac_info() if self.info is None else None

            return
        if key in ("tab","left","right","1","2") and self.stage=="menu":
            return self.direction_to({"1":0,"2":1,"left":0,"right":1}.get(key,1-self.direction))
        opts=self.options()
        if key=="up":self.line=(self.line-1)%len(opts)
        elif key=="down":self.line=(self.line+1)%len(opts)
        elif key=="enter":self.choose(opts[self.line][0])
        elif key.startswith("rc:"):self.choose(key[3:])
        elif not self.direction and self.stage=="menu" and key in ("c","a","g","h"):
            self.choose(dict(c="codex",a="claude",g="agy",h="local")[key])
        elif self.direction and key=="+" and self.stage=="menu":self.choose("manual")

    def draw(self,c):
        w=min(102,c.w-4);x=(c.w-w)//2
        y=2 if c.h>=24 else 0
        tall=c.h>=31 and w>=61
        c.put(x,y,"远程控制",INK,bold=True)
        if tall:c.put(x+12,y,"/  Remote Control",DIM)
        c.button(x+w-10,y," Esc 返回 ","esc",DIM,CARD)
        y+=2
        left=(w-1)//2
        for i,(label,tag) in enumerate([("1  访问本机","in"),("2  连接服务器","out")]):
            a=x+i*(left+1);tw=left if i==0 else w-left-1
            bg=SEL if i==self.direction else CARD
            c.bar(a,y,tw,3 if tall else 1,bg,tag)
            if tall:c.put(a,y,"▔"*tw,BLUE if i==self.direction else RULE,bg)
            c.put(a+max(0,(tw-width(label))//2),y+int(tall),fit(label,tw),BLUE if i==self.direction else DIM,bg,True)
        y+=5 if tall else 2
        if self.stage=="manual":
            c.put(x,y,"SSH 地址",BLUE,bold=True)
            c.bar(x,y+2,w,1,CARD)
            c.put(x+1,y+2,fit(self.edit or "user@host:端口",w-4,True)+"▏",INK if self.edit else DIM,CARD)
            c.put(x,y+4,fit("不填写密码或私钥。回车后选择连接方式。",w),DIM)
            if c.h>y+7:c.button(x,y+6," ↵ 选择连接方式 ","continue",BLUE,SEL)
            return
        if self.stage in ("confirm","local"):
            if self.stage=="local" and self.info is None:
                now=link_status()
                title="Herdr Link  /  "+link_label()
                lines=[("在 Mac 端授权一台 iPhone，接回当前 Herdr 会话。",INK),
                       ("1   手机打开 Tailscale，并连接与 Mac 相同的账号。",BLUE),
                       ("2   在 Mac 的 Herdr Link 核对手机地址并批准设备。",BLUE),
                       ("3   Termius 添加主机，地址取自 Herdr Link 第 03 区。",BLUE),
                       ("SSH 端口 22     用户名 herdr     密码和密钥留空",MINT),
                       ("首次连接请核对主机指纹。不要使用公网 IP 或手机自己的地址。",DIM),
                       ("Ctrl+B 再按 q 可分离。授权、暂停和撤销在 Mac 菜单栏完成。",DIM)]
                if now.get("attached"):lines.insert(0,("手机已进入终端。",MINT))
                button=(" F 在 Mac 打开 Herdr Link ","link_app")
            elif self.stage=="local":
                loaded,hostname=self.info
                status={True:"SSH 服务已加载",False:"SSH 服务未加载",None:"请检查远程登录设置"}[loaded]
                title="接入整个 Herdr"
                lines=[(status,GOLD if not loaded else MINT),("仅在受信网络中使用，并限制允许登录的用户。",DIM),
                      ("macOS 系统设置 → 通用 → 共享 → 远程登录",INK),
                      ("在另一台电脑执行，或将地址用于手机 SSH 客户端",DIM),
                      ("ssh -t "+(hostname or "用户@主机")+" /opt/homebrew/bin/herdr",MINT),
                      ("登录后也可以运行 /opt/homebrew/bin/herdr。远程会话可以操作整个终端。",DIM),
                      ("本地 .local 地址通常只在同一局域网可用，跨网请使用可信的专用网络。",DIM)]
                button=(" S 返回 iPhone 配对 ","ssh_info")
            else:
                title,*parts=DESCR[self.kind]
                target=self.target if self.direction else compact(project(self.target_ref))
                lines=[(clean(target),BLUE)]+[(m,DIM if i else INK) for i,m in enumerate(parts)]
                if self.kind=="agy":lines.append(("已有独立会话可直接输入 /remote-control。",DIM))
                if self.kind=="codex":lines.append(("这是 Codex 的实验性功能。完整主机访问需要账号授权。",GOLD))
                lines.append((clean(" ".join(command(self.kind,self.target))),MINT))
                button=(" Y 确认并打开独立标签 ","confirm")
            c.put(x,y,fit(title,w),INK,bold=True);y+=2
            texts=[]
            for line,fg in lines:
                texts+=[(part,fg) for part in wrap(line,w)]
                if c.h>=27:texts.append(("",fg))
            n=max(1,c.h-y-4)
            self.scroll=max(0,min(self.scroll,len(texts)-n))
            for j,(line,fg) in enumerate(texts[self.scroll:self.scroll+n]):c.put(x,y+j,line,fg,n=w)
            at=min(c.h-3,y+len(texts)+1)
            c.button(x,at,button[0],button[1],BG,MINT)
            if self.stage=="local" and self.info is None and w>=55:
                c.button(x+30,at," S 系统 SSH 说明 ","ssh_info",DIM,CARD)
            if self.stage=="confirm" and self.kind in ("claude","agy") and w>=57:
                p=next((p for p in self.d.in_project(self.kind)),None)
                if p:c.button(x+30,at," E 切回原会话 ","existing",BLUE,CARD)
            if len(texts)>n:c.put(x,c.h-2,fit("↑↓ 滚动查看详情",w),DIM)
            return
        subtitle=clean(self.target) if self.stage=="target" else ("选择 SSH 目标" if self.direction else "从手机或另一台电脑访问这台 Mac")
        c.put(x,y,fit(subtitle,w),INK,bold=True);y+=1
        c.put(x,y,"─"*w,RULE);y+=1
        opts=self.options()
        room=max(1,c.h-y-4)
        step=4 if tall and room>=len(opts)*4 else 3 if room>=len(opts)*3 else 2 if room>=len(opts)*2 else 1
        cap=max(1,room//step)
        self.off=max(0,min(self.line,len(opts)-cap,max(self.off,self.line-cap+1)))
        for i,(key,label,desc) in enumerate(opts[self.off:self.off+cap],self.off):
            pos=y+(i-self.off)*step
            tone={"codex":MINT,"claude":PEACH,"agy":LILAC}.get(key,BLUE)
            badge={"codex":"C","claude":"A","agy":"G","local":"H","manual":"+"}.get(key,"›")
            bg=SEL if self.line==i else CARD if step==4 else BG
            c.bar(x,pos,w,3 if step==4 else min(step,2),bg,"rc:"+key)
            if step==4:
                for row in range(3):c.put(x,pos+row,"▌",tone,bg)
                pos+=1
            c.put(x+1,pos,badge,tone,bg,True)
            c.put(x+4,pos,fit(label,w-8),INK,bg,True)
            c.put(x+w-2,pos,"›",tone,bg)
            if step>1:c.put(x+4,pos+1,fit(desc,w-7),DIM,bg)
        if not self.direction and tall and room>=len(opts)*step+4:
            yy=y+len(opts)*step+1
            c.put(x,yy,"已有会话",INK,bold=True)
            c.put(x,yy+1,fit("Claude Code  /rc       Antigravity  /remote-control",w),MINT)
        c.put(x,c.h-3,fit("先选目标，再确认连接。密码由 SSH 客户端处理。" if self.direction else "登录、配对和审批由官方客户端处理。",w),DIM)
        c.put(x,c.h-2,fit("← → 切换方向   ↑↓ 选择   ↵ 详情",w),BLUE)

if __name__=="__main__":run_link()
