"""Herdr Link | isolated mobile navigation on a private PTY.

No second workspace and no shared page cursor: the phone menu runs in this client.
A selected terminal uses Herdr's explicit controller without forced takeover.
"""
from __future__ import annotations
import os,sys,signal,time,select,termios,tty
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from desk import Desk,Decoder,ERRORS
import runtime as rt
from runtime import DeskError, snapshot, home, current, project, collect, api, clean, KEYS, NAMES
from remote import Remote,link_status
from accounts import Accounts
from paint import Canvas,style,fit,width,ESC,BLUE,PEACH,INK,LILAC,MINT,SEL,DIM,BG,CARD,GOLD,TONES,TINT
import mobile,layout,touch
from stream import Channel,write_all

ERRORS.update(busy="此终端暂不可接入，已保留原来的控制连接",bad_target="这个终端已更换，请重新选择",
              closed="已退出此窗格",badframe="终端帧异常，请重新选择",overrun="终端暂时繁忙，请重连")
MOUSE=ESC+"?1000h"+ESC+"?1006h"+ESC+"?2004h"+ESC+"?1004h"
DISMISS=ESC+"?2004l"+ESC+"?1004l"+ESC+"?1006l"+ESC+"?1000l"
REPAINT=ESC+"0m"+ESC+"?25l"+ESC+"?7l"+ESC+"2J"+ESC+"H"+MOUSE

class PhoneDecoder(Decoder):
    """Accept old six-byte X10 taps as well as xterm SGR events.

    Parse binary coordinates before UTF-8 decoding. Their bytes can resemble a
    normal accelerator (e.g. the letter A); never fall through as menu input.
    """
    def __init__(self,view=None):
        super().__init__()
        self.partial=b''
        self.late=False
        self.view=view
        self.began=None
    @property
    def pending(self):return not self.late and (bool(self.partial) or super().pending)
    def expire(self):
        if time.monotonic()>=self.deadline and (self.partial or self.buf.startswith("\x1b[<")):
            # Consume the tail as coordinates even after the tap itself has expired.
            self.late=True;self.began=()
            return []
        return super().expire()
    def feed(self,raw):
        self.late=False
        frame=None if self.left and not raw.startswith(b'[') else self.began
        if self.view and frame is None:frame=self.view() or ()
        if self.stuck and raw==b'\x03':return super().feed(raw)
        if self.left and raw.startswith(b'['):
            raw=b'\x1b'+raw;self.left=False;self.recovered=True
        if self.partial:
            raw=self.partial+raw;self.partial=b''
        if self.captured is None and self.buf in ('\x1b','\x1b['):
            raw=self.buf.encode('ascii')+raw;self.buf=''
        out=[]
        while raw:
            i=raw.find(b'\x1b[M')
            if i<0:
                out.extend(super().feed(raw))
                break
            if i:out.extend(super().feed(raw[:i]))
            raw=raw[i:]
            if self.captured is not None:
                out.extend(super().feed(raw[:3]));raw=raw[3:];continue
            self.recovered=False
            if len(raw)<6:
                self.partial=raw;self.deadline=time.monotonic()+.25
                break
            b,x,y=raw[3]-32,raw[4]-33,raw[5]-33
            raw=raw[6:]
            if b in (0,64,65) and min(x,y)>=0:
                out.append(("mouse",(b,x,y)))
        if self.buf.startswith("\x1b[<"):
            self.deadline=time.monotonic()+.25
        self.began=frame if self.pending else None
        if frame==():return [event for event in out if event[0]!="mouse"]
        if self.view:
            return [("tap",(frame,data)) if op=="mouse" else (op,data) for op,data in out]
        return out

class Handheld(Desk):
    independent=True
    def __init__(self):
        super().__init__()
        self.channel=None
        self.prefix=False
        self.done=False
        self.size=os.get_terminal_size(0)
        self.changing=False
        self.decoder=PhoneDecoder(self.tap_view)

        self.first_load=True
        self.new_mode=False
        self.last_term=None
        self.was_user=False
        self.clock=time.monotonic
        self.checked_key=False
        self.checked_tap=False
        self.reported_test=0
        self.test_report=None
        if os.environ.pop("HERDR_TEST_RESULT","")=="3":
            try:
                import stat
                if stat.S_ISFIFO(os.fstat(3).st_mode):
                    os.set_inheritable(3,False);self.test_report=3
            except OSError:pass
        self.status_at=0
        self.cur_stats={}
    def refresh(self):
        s=snapshot()
        self.manager.poll()
        self.connection=dict(link_status(),attached=True,cols=self.size.columns,rows=self.size.lines)
        self.s=s
        self.rows=collect(s,self.processes)
        if self.first_load:
            focused=current(s)
            if focused and not home(focused):
                self.picked=self.lastref=focused["pane_id"]
            self.first_load=False
        if not self.lastref or not current(s,self.lastref):
            self.lastref=self.rows[0]['pane_id'] if self.rows else ''
        self.validate_selection()
        self.stale=False;self.error_count=0
        self.next=time.monotonic()+(1.2 if self.rows else 2)
        self.dirty=True
    def ref(self):
        item=current(self.s,self.lastref) if self.lastref else None
        return item or (self.rows[0] if self.rows else None) or current(self.s) or {}
    def clear(self):
        super().clear()
        self.new_mode=False;self.prefix=False
    def leave(self,message=""):
        if self.channel:
            self.channel.close()
            self.channel=None
        self.clear()
        self.last=None;self.decoder=PhoneDecoder(self.tap_view);self.next=0;self.handoff=0
        self.dirty=True
        write_all(REPAINT.encode())
        if message:self.notify(message)
    def switch(self,pid):
        s=snapshot();item=current(s,pid)
        if not item or home(item):raise DeskError("pane_gone")
        known=current(self.s,pid)
        if known and known.get("terminal_id")!=item.get("terminal_id"):raise DeskError("bad_target")
        if self.channel:self.channel.close()
        self.s=s
        self.picked=self.lastref=pid
        self.clear()
        self.channel=Channel(item,*self.size)
        self.last_term=item["terminal_id"]
        self.dirty=False;self.last=None;self.decoder=PhoneDecoder(self.tap_view)
        self.changing=False
        write_all((REPAINT+ESC+"2;2H"+style(MINT,BG,True)+"正在接回终端…").encode()+self.channel.footer(True))
    def choose(self,pid):
        if not pid:
            self.notify("暂无会话，按 T 打开终端");return
        self.switch(pid)
    def start(self,k,forced):
        self.clear()
        self.refresh()
        kind=KEYS[k]
        if kind and not forced:
            hits=self.in_project(kind)
            if len(hits)==1:self.choose(hits[0]['pane_id']);return
            if len(hits)>1:
                self.filter_kind=kind;self.picked=hits[0]['pane_id']
                self.notify("按数字选择；N 再按字母另开",2)
                return
        self.notify("正在新建 "+NAMES.get(kind,"终端")+"…")
        self.draw()
        # Create background tabs; never move the desktop client just to open a phone view.
        pid=rt.launch(self.ref(),kind,True)
        self.switch(pid)
    def open_project(self):
        existing=next((p for p in self.rows if project(p)==str(self.folder)),None)
        if existing:self.choose(existing['pane_id']);return
        info=api("workspace.create",cwd=str(self.folder),label=clean(self.folder.name)[:40] or "/",focus=False)
        self.switch(info['root_pane']['pane_id'])
    def adjacent(self,direction):
        s=snapshot()
        pp=[p for p in s['panes'] if not home(p)]
        ix=next((i for i,p in enumerate(pp) if p['terminal_id']==self.last_term),None)
        if ix is not None and len(pp)>1:self.switch(pp[(ix+direction)%len(pp)]['pane_id'])
        else:self.leave()
    def act(self,k):
        self.dirty=True
        if not k:return
        if self.prefix:
            self.prefix=False
            if k=="q":self.done=True
            else:self.clear()
            return
        if k=="\x02":self.prefix=True;self.notify("回车  首页  ·  q  断开手机，保留任务");return
        free_text=self.find or self.renaming or (isinstance(self.subpage,Remote) and self.subpage.stage=="manual")
        if self.view=="diagnose":
            if k in ("q","Q","esc","0","backhome","enter"):self.clear()
            return
        if free_text:return super().act(k)
        if k in ("0","diagnose") and self.subpage is None and not self.view:
            self.clear();self.view="diagnose"
            self.checked_key=(k=="0");self.checked_tap=(k=="diagnose");self.reported_test=0
            return
        if k in ("esc","q","Q","clear","backhome") and self.new_mode:
            self.clear();return
        if k=="backhome":self.clear();return
        if len(k)==1 and k.isascii():k=k.lower()
        if self.subpage or self.view:return super().act(k)
        if k in ("pageup","pagedown","nextpage","prevpage") and self.last:
            rows=self.filtered()
            if rows:
                next_=k in ("pagedown","nextpage")
                where=next((i for i,p in enumerate(rows) if p['pane_id']==self.picked),0)
                step=max(1,len(self.last.numbers))
                self.first=min(len(rows)-1,self.first+step) if next_ else max(0,self.first-step)
                self.picked=rows[self.first]["pane_id"]
            return
        if k in ('n','new_mode'):
            self.new_mode=not self.new_mode
            self.msg=""
            return
        if self.new_mode and (k=="enter" or k==" "):
            self.notify("请选择要新建的助手，或按 T 新建终端",1.6);return
        if self.new_mode and (k in KEYS or k.startswith("open:")):
            return self.start(k[-1],True)
        if k in ("1","2","3","4","5","6","7","8","9") and self.last:
            i=int(k)-1
            if i<len(self.last.numbers):return self.choose(self.last.numbers[i])
            self.notify("没有这个编号，请选择页面左侧已有数字",2);return
        if k in ("q","0") and not self.forced_list():self.clear();return
        if k=="back":self.clear();return
        if k=="enter" and not self.filtered():self.notify("按 C、A、G 或 T 新建",1.6);return
        if k=="q" and self.forced_list():self.clear();return
        return super().act(k)
    def draw(self):
        if self.channel:return
        w,h=self.size
        if self.view=="diagnose":
            c=Canvas(w,h)
            mobile.diagnostic(c,self)
            # Only the explicit self-test reports success flags. Never send text.
            verdict=int(self.checked_key)+2*int(self.checked_tap)
            if self.test_report is not None and verdict and verdict!=self.reported_test:
                try:os.write(self.test_report,bytes([verdict]))
                except OSError:self.test_report=None
                self.reported_test=verdict
        elif not self.s:
            c=Canvas(w,h)
            c.put(1,1,"正在连接本机 Herdr…",MINT)
        elif not self.view and not self.subpage and not self.forced_list() and (self.duo!="board" or self.new_mode):
            c=Canvas(w,h)
            touch.home(c,self)
        else:
            c=layout.layout(self,w,h)
        if self.prefix:
            c.bar(0,h-1,w,1,SEL)
            c.put(1,h-1,fit("回车 首页   q 断开并保留任务",w-2),GOLD,SEL,True)
        if self.msg and time.monotonic()<self.msg_until and h>=4:
            y=h-3 if h>=16 else h-2;c.bar(0,y,w,1,CARD);c.put(1,y,fit(self.msg,w-2),GOLD,CARD,True)
        c.paint(self.last)
        c.targets=tuple((p["pane_id"],p.get("terminal_id")) for p in self.rows)
        self.last=c;self.dirty=False
    def tap_view(self):
        if self.last and not self.changing and not self.stale and not self.dirty:
            return self.size,self.last.hits,self.last.targets
    def menu_input(self,events):
        for op,value in events:
            if self.channel or self.done:break
            if op=="tap":
                frame,value=value
                if not frame or frame!=self.tap_view():continue
                op="mouse"
            if op in ("stuck","cancel_paste"):self.event((op,value));continue
            if self.view=="diagnose":
                if op=="key" and value in ("q","Q","0","esc","enter"):
                    self.clear();continue
                if op=="mouse" and value[0]==0:
                    if self.last and self.last.click(value[1],value[2])=="esc":self.clear();continue
                    self.checked_tap=True
                elif op in ("key","paste"):self.checked_key=True
                self.dirty=True
                continue
            if op=='paste' and not self.renaming and not self.find and self.subpage is None and not self.view:
                # Some input methods present a single key as a paste. Never execute a pasted command.
                short=value
                if len(short)==1 and short.lower() in '0123456789uq?/bdicagtmnorv':self.act(short)
                else:self.notify("首页用数字选择会话；进入后再输入文字",2)
                continue
            if op=='key' and value=='\x0c':self.last=None;self.next=0;self.dirty=True;continue
            self.event((op,value))
    def routed(self,action):
        if action=='home':self.leave()
        elif action=='end':self.done=True
        elif action in ('next','prev'):self.adjacent(1 if action=='next' else -1)
    def run(self):
        original=termios.tcgetattr(0)
        def resize(*_):self.changing=True
        def stop(*_):self.done=True
        rd,wr=os.pipe();os.set_blocking(rd,False);os.set_blocking(wr,False)
        old=signal.set_wakeup_fd(wr)
        signal.signal(signal.SIGWINCH,resize)
        signal.signal(signal.SIGHUP,stop);signal.signal(signal.SIGTERM,stop)
        tty.setraw(0)
        try:
            write_all((ESC+'?1049h'+REPAINT).encode())
            while not self.done:
                try:
                    now=time.monotonic()
                    if self.changing:
                        self.changing=False;size=os.get_terminal_size(0)
                        if size!=self.size:
                            self.size=size
                            if self.channel:self.channel.resize(*size)
                            else:self.dirty=True;self.last=None
                    if not self.channel:
                        if now>=self.next:
                            try:self.refresh()
                            except (OSError,ValueError,DeskError,KeyError):
                                self.stale=True;self.error_count+=1;self.next=now+min(4,self.error_count)
                                self.notify("正在重连 Herdr…",5)
                        if self.msg and self.msg_until<=now:self.msg='';self.dirty=True
                        if self.dirty:self.draw()
                    channel=self.channel
                    fds=[0,rd];out=[]
                    if channel:
                        fds.append(channel.fd)
                        if channel.inqueue:out.append(channel.inputfd)
                        if not channel.ready and now>channel.since+4:
                            self.leave("终端暂未就绪，请重新选择");continue
                        due=channel.deadline if channel.rest else (now+3 if channel.ready else now+.3)
                    else:
                        due=self.next
                        if self.decoder.pending:due=min(due,self.decoder.deadline)
                        if self.msg:due=min(due,self.msg_until)
                    read,write,_=select.select(fds,out,[],max(0,due-time.monotonic()))
                    if rd in read:os.read(rd,4096);continue
                    if self.done:break
                    if channel and channel.inputfd in write:channel.flush()
                    if 0 in read:
                        data=os.read(0,32768)
                        if not data:break
                        if channel:self.routed(channel.process(data))
                        else:self.menu_input(self.decoder.feed(data))
                    if self.channel is not channel:continue
                    if channel:
                        if channel.rest and time.monotonic()>=channel.deadline:self.routed(channel.process(b'',True))
                        if self.channel is channel and channel.fd in read:channel.drain()
                    elif self.decoder.pending:self.menu_input(self.decoder.expire())
                except (ValueError,OSError,DeskError,IndexError,KeyError) as e:
                    if isinstance(e,OSError) and e.errno in (5,9) and not self.channel:break
                    msg=ERRORS.get(str(e),"连接已释放，原会话保留")
                    if self.channel:self.leave(msg)
                    else:self.notify(msg)
        finally:
            if self.channel:self.channel.close()
            signal.set_wakeup_fd(old)
            os.close(rd);os.close(wr)
            try:write_all((DISMISS+ESC+"?7h"+ESC+"?25h"+ESC+"0m"+ESC+"?1049l").encode())
            except OSError:pass
            try:termios.tcsetattr(0,termios.TCSADRAIN,original)
            except termios.error:pass

if __name__=='__main__':
    if not os.isatty(0) or os.getuid()==0:raise SystemExit(1)
    rt.HANDHELD=True
    if os.environ.get('HERDR_HANDHELD')=='1':rt.ROOT=rt.BASE/'.config/herdr/desk'
    Handheld().run()
