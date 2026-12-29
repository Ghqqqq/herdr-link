"""One connection-scoped bridge for Herdr Link touch clients. Stdio only.
The Go host authenticates the requesting Tailscale node. All actions use a
live terminal ID and release on disconnect. Input and frames never go to disk.
"""
from __future__ import annotations
import base64,collections,json,os,re,select,signal,sys,time,unicodedata
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import runtime as rt
from runtime import DeskError,snapshot,home,project,clean,current,collect
from remote import link_status
from accounts import Manager,number,stamp,weekly_only
from stream import Channel,write_all
from reading import Reader,preload_idle,is_alt_candidate

KEYS={"enter":b"\r","esc":b"\x1b","tab":b"\t","space":b" ","up":b"\x1b[A","down":b"\x1b[B",
      "left":b"\x1b[D","right":b"\x1b[C","backspace":b"\x7f","ctrl-c":b"\x03","ctrl-u":b"\x15",
      "home":b"\x1b[H","end":b"\x1b[F","pageup":b"\x1b[5~","pagedown":b"\x1b[6~"}
ERRORS=dict(busy="终端正在被其他客户端操作，请先返回会话列表再重试",closed="会话已退出或被关闭",
            badframe="终端内容更新失败，请重新打开会话",overrun="终端繁忙，请稍后再试",
            target="会话已变化，请回到列表重新选择",ready="终端尚未就绪，请等待画面加载",
            invalid="操作无效，请刷新后重试",text="输入含不支持的控制符，或超过 16 KB",
            already_starting="正在启动会话，请稍候",agent_not_ready="标签已创建，请在 Mac 上查看助手的启动提示",
            shell_timeout="标签已保留，终端仍在启动",duplicate="此操作已处理，请先检查屏幕",
            unavailable="Mac 上的 Herdr 暂时不可用",nonce="请求标识无效，请重新连接")
def emit(obj):
    write_all(json.dumps(obj,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()+b'\n')
def die(*_):raise SystemExit
def check(ok,code="invalid"):
    if not ok:raise DeskError(code)
def size(o):
    w,h=o.get("cols"),o.get("rows")
    check(type(w) is int and type(h) is int and 24<=w<=200 and 6<=h<=90)
    return w,h
def percent(item,key,deadline):
    d=stamp(item['usage'].get(deadline))
    return None if d and time.time()>=d else number(item['usage'].get(key))
def typed(msg):
    text=msg.get("text")
    check(type(text) is str and 0<len(text)<=16384 and isinstance(msg.get("submit"),bool),"text")
    text=text.replace("\r\n","\n").replace("\r","\n")
    check(all(ch=='\n' or unicodedata.category(ch) not in ("Cs","Cc") for ch in text),"text")
    raw=text.encode()
    check(len(raw)<=16384 and (msg["submit"] or b'\n' not in raw),"text")
    return raw

class Terminal(Channel):
    @staticmethod
    def size(w,h):return w,h
    def drain(self):
        limit=0
        while limit<256*1024:
            try:chunk=os.read(self.fd,65536)
            except BlockingIOError:break
            if not chunk:raise DeskError("closed" if self.ready else "busy")
            limit+=len(chunk)
            self.buf+=chunk
            check(len(self.buf)<2*1024*1024,"badframe")
            lines=self.buf.split(b'\n');self.buf=lines.pop()
            for line in lines:
                if not line:continue
                msg=json.loads(line)
                if msg.get('type')=='terminal.closed':raise DeskError("closed")
                if msg.get('type')!='terminal.frame' or msg.get('encoding')!='ansi':continue
                if (msg.get('width'),msg.get('height'))!=(self.width,self.height):continue
                full=bool(msg.get('full'))
                if not full and (not self.ready or self.pending_size):continue
                content=msg.get("bytes")
                check(isinstance(content,str) and len(content)<1500000,"badframe")
                if not self.ready:
                    self.ready=True
                    emit(dict(type="attached",id=self.tid))
                self.pending_size=False
                self.generation+=1
                emit(dict(type="frame",id=self.tid,cols=self.width,rows=self.height,full=full,bytes=content))

class Client:
    def __init__(self):
        self.reader=Reader(emit)
        self.processes=rt.Processes()
        self.ch=None;self.due=0;self.last=None;self.ui=Manager();self.seen=collections.deque(maxlen=256)
        self.last_term=None;self.msgbuf=b'';self.offline=False
    def state(self,force=False):
        now=time.monotonic()
        self.due=now+(4 if self.ch else 1.15)
        s=snapshot()
        self.ui.poll()
        items=collect(s,self.processes)
        data=link_status()
        rows=[]
        for p in items:
            key=p["terminal_id"]
            if not re.fullmatch(r"term_[A-Za-z0-9_-]{1,96}",key):continue
            kind=p['kind'] if p['kind'] in rt.NAMES else 'shell'
            rows.append(dict(id=key,kind=kind,title=clean(p["desk_title"])[:96],state=p["state"],
                folder=clean(p["folder"])[:58],recent=(key==self.last_term if self.last_term else p['pane_id']==s.get('focused_pane_id'))))
        usage=[]
        for i,account in enumerate(self.ui.items("codex")):
            usage.append(dict(label=f"账号 {i+1}",active=bool(account["active"]),
                remaining=percent(account,"remainingPercent","resetsAt"),
                hour=None if weekly_only(account) else percent(account,"fiveHourRemainingPercent","fiveHourResetsAt"),
                stale=not account['fetched'] or time.time()-account['fetched']>900))
        path=data.get('route','')
        rtt=data.get('rtt',0)
        obj=dict(type="state",sessions=rows,usage=usage,route=path if path in ("direct","relay") else "",
                 rtt=rtt if type(rtt) is int and 0<rtt<100000 else 0)
        if force or obj!=self.last:emit(obj)
        self.offline=False;self.last=obj
    def target(self,tid):
        check(type(tid) is str and re.fullmatch(r"term_[A-Za-z0-9_-]{1,96}",tid),"target")
        p=next((p for p in snapshot()["panes"] if p.get('terminal_id')==tid and not home(p)),None)
        check(p is not None,'target')
        return p
    def close(self,inform=True):
        self.reader.clear()
        ch,self.ch=self.ch,None
        if ch:
            ch.close();self.due=0
            if inform:emit(dict(type='detached',id=ch.tid))
    def attach(self,p,dims,prefetch=False):
        self.close()
        if prefetch:
            self.reader.seed=preload_idle(p)
            p=self.target(p["terminal_id"])
        self.ch=Terminal(p,*dims)
        self.ch.alt=is_alt_candidate(p)
        self.last_term=self.ch.tid
        self.due=time.monotonic()+1
    def action(self,m):
        check(isinstance(m,dict))
        t=m.get('type')
        check(type(t) is str)
        nonce=m.get("nonce","")
        check(type(nonce) is str and re.fullmatch(r"[a-zA-Z0-9_-]{0,96}",nonce),"nonce")
        if t in ('input','key','launch','rename'):check(bool(nonce),'nonce')
        if nonce:
            check(nonce not in self.seen,"duplicate");self.seen.append(nonce)
        if t=="refresh":
            self.state(True)
        elif t=="attach":
            dims=size(m)
            self.attach(self.target(m.get("id")),dims,m.get("prefetch") is True)
        elif t=="launch":
            dims=size(m)
            kind=m.get("kind");ref=m.get("ref","")
            check(type(ref) is str and kind in ('codex','claude','agy','shell'))
            seed=self.target(ref) if ref else rt.reference(snapshot())
            check(seed is not None,"target")
            pid=rt.launch(seed,kind if kind!='shell' else '',True)
            target=current(snapshot(),pid)
            check(target is not None and not home(target),"target")
            self.attach(target,dims)
        elif t=="rename":
            p=self.target(m.get('id'));title=m.get("title")
            check(type(title) is str and 1<=len(clean(title))<=64)
            rt.api("pane.rename",pane_id=p["pane_id"],label=clean(title));self.due=0
        else:
            ch=self.ch
            check(ch is not None and m.get('id')==ch.tid,"target")
            if t=='history':
                count=m.get("lines",384)
                check(type(count) is int and 60<=count<=2400)
                self.reader.request(count)
            elif t=='detach':self.close()
            elif t=="resize":
                ch.resize(*size(m));ch.since=time.monotonic()
            else:
                check(ch.ready,"ready")
                if t=="input":
                    raw=typed(m)
                    # Bracket the complete paste, then submit explicitly and separately.
                    ch.input(b'\x1b[200~'+raw+b'\x1b[201~')
                    if m['submit']:
                        time.sleep(.046);ch.input(b'\r')
                elif t=="key":
                    key=m.get("key");check(type(key) is str and key in KEYS)
                    ch.input(KEYS[key])
                elif t=="scroll":
                    direction=m.get("direction");amt=m.get("lines")
                    check(direction in ("up","down") and type(amt) is int and 1<=amt<=60)
                    if ch.alt and m.get('grouped') is True:
                        # Alternate applications get one wheel event per
                        # command, independent of the line count in that command.
                        # Coalesce one gesture into at most 10 local ticks.
                        for _ in range(min(10,max(1,(amt+2)//3))):
                            ch.enqueue('scroll',direction=direction,lines=1)
                    else: ch.enqueue('scroll',direction=direction,lines=amt)
                else:raise DeskError("invalid")
        if nonce:emit(dict(type="ack",nonce=nonce))
    def error(self,e,m=None):
        nonce=(m or {}).get('nonce','') if isinstance(m,dict) else ''
        if not isinstance(nonce,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}',nonce):nonce=''
        emit(dict(type="error",nonce=nonce,message=ERRORS.get(str(e),"操作未完成，请刷新会话列表")))
    def run(self):
        signal.signal(signal.SIGTERM,die);signal.signal(signal.SIGHUP,die)
        try:
            while True:
                now=time.monotonic()
                if now>=self.due:
                    try:self.state()
                    except (OSError,KeyError,ValueError,DeskError):
                        if not self.offline:self.error("unavailable")
                        self.offline=True;self.due=now+3;self.last=None
                ch=self.ch
                self.reader.tick(ch,now)
                fds=[0];out=[]
                if ch:
                    if (not ch.ready or ch.pending_size) and now-ch.since>5:
                        self.error('busy');self.close();continue
                    fds.append(ch.fd)
                    if ch.inqueue:out.append(ch.inputfd)
                ready,writable,_=select.select(fds,out,[],max(0,min(.035 if self.reader.future else .45,self.due-time.monotonic())))
                if 0 in ready:
                    data=os.read(0,65536)
                    if not data:return
                    self.msgbuf+=data
                    if len(self.msgbuf)>256*1024:return
                    lines=self.msgbuf.split(b'\n');self.msgbuf=lines.pop()
                    for line in lines:
                        m=None
                        try:
                            m=json.loads(line)
                            self.action(m)
                        except (OSError,KeyError,ValueError,TypeError,DeskError) as err:self.error(err,m)
                if ch and self.ch is ch:
                    try:
                        if ch.inputfd in writable:ch.flush()
                        if ch.fd in ready:ch.drain()
                    except (ValueError,OSError,KeyError,DeskError) as err:
                        self.error(err);self.close()
        finally:self.close(False);self.reader.stop()
if __name__=="__main__":
    if os.getuid()==0 or os.isatty(0):raise SystemExit(1)
    rt.HANDHELD=True
    try:Client().run()
    except (BrokenPipeError,ConnectionResetError):pass
