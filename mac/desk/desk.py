"""Herdr TUI · Dusk. Interactive home tab and contextual entry points."""
import codecs
import os
import re
import select
import signal
import sys
import termios
import time
import tty
from pathlib import Path

# The launcher uses python -I. Load helpers only from the private installation.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from runtime import (
    PANE, BASE, KEYS, LABELS, NAMES, DeskError, Processes, api, clean, collect, compact,
    current, focus, home, launch, matching, open_home, project, report, snapshot,
)
from layout import layout
from remote import Remote,run_link,link_status
from accounts import Accounts, Manager
from paint import ESC

GROUPS = (("blocked","stopped"), ("working","booting","background"), ("done",),
          ("idle","shell","unknown"))
GROUP_NAMES = ("待处理","进行中","已完成","空闲与终端")
ERRORS = {"agent_pane_busy":"终端正在初始化，请稍后再试",
          "shell_timeout":"新标签页已保留，终端尚未就绪",
          "agent_not_ready":"新标签页已经打开，请查看助手的启动提示",
          "already_starting":"助手正在启动，请稍候", "kind":"暂不支持这个助手",
          "pane_gone":"该窗格已关闭，列表已刷新","pane_not_found":"该窗格已关闭，列表已刷新",
          "not_started":"未能启动首页，请检查本地运行环境"}

class Desk:
    def __init__(self):
        self.s={}
        self.processes=Processes()
        self.rows=[]
        self.picked=""
        self.lastref=""
        self.first=0
        self.scrolls=[0,0,0,0]
        self.mode="board"
        self.view=""
        self.query=""
        self.find=False
        self.only_alert=False
        self.filter_kind=""
        self.lane=None
        self.draft=""
        self.renaming=""
        self.folder=BASE
        self.dirs=[]
        self.dline=self.scroll=self.guide_row=0
        self.msg=""
        self.msg_until=self.next=0
        self.active=True
        self.dirty=True
        self.last=None
        self.cache={}
        self.stale=False
        self.error_count=0
        self.handoff=0
        self.manager=Manager()
        self.subpage=None
        self.duo='auto'
        self.connection=link_status()
        self.last_action=None
        self.locations=[(name, path) for name,path in [
             ("主目录",BASE), ("桌面",BASE/"Desktop"), ("文稿",BASE/"Documents"),
             ("下载",BASE/"Downloads"),("Codex",BASE/"Documents"/"Codex")] if path.is_dir()]

    def notify(self,text,seconds=4):
        self.msg=text
        self.msg_until=time.monotonic()+seconds
        self.dirty=True

    def refresh(self):
        s=snapshot()
        self.s=s
        self.manager.poll()
        self.connection=link_status()
        old_active=self.active
        self.active=s.get("focused_pane_id")==PANE
        active=current(s)
        if not self.active and active and not home(active):
            self.lastref=active["pane_id"]
            if old_active:
                self.clear()
        if not old_active and self.active:self.last=None
        self.rows=collect(s,self.processes)
        if not self.lastref or not any(p["pane_id"]==self.lastref for p in self.rows):
            anchor=current(s,PANE)
            here=next((p for p in self.rows if anchor and p["workspace_id"]==anchor["workspace_id"]
                       and project(p)==project(anchor)),None)
            self.lastref=(here or (self.rows[0] if self.rows else {})).get("pane_id","")
        self.validate_selection()
        self.stale=False
        self.error_count=0
        self.dirty=True
        self.next=time.monotonic()+(1.25 if self.active else 2.4)
        report(s,self.rows,self.cache,self.lastref or None)
        message=((current(s,PANE) or {}).get("tokens") or {}).get("hd_page_request","")
        if self.active and message and message!=self.last_action:
            self.last_action=message
            which=message.split(".",1)[0]
            if which in ("remote","accounts"):
                self.show(which)

    def show(self,which):
        self.clear()
        self.view=which
        self.subpage=Remote(self) if which=="remote" else Accounts(self.manager,self)
        self.dirty=True

    def ref(self):
        return current(self.s,self.lastref) or current(self.s,PANE) or current(self.s) or {}

    def groups(self):
        return [[p for p in self.rows if p["state"] in group] for group in GROUPS]

    def attention(self):
        return [p for p in self.rows if p["state"] in GROUPS[0]]

    def filtered(self):
        terms=self.query.casefold().split()
        out=[]
        for p in self.rows:
            if self.only_alert and p["state"] not in GROUPS[0]:continue
            if self.lane is not None and p["state"] not in GROUPS[self.lane]:continue
            if self.filter_kind and (p["kind"]!=self.filter_kind or p["workspace_id"]!=self.ref().get("workspace_id") or project(p)!=project(self.ref())):continue
            text=" ".join([p["desk_title"],compact(project(p)),p["space"],p["kind"],
                  p["tab_label"],LABELS[p["state"]],NAMES.get(p["kind"],""),p["state"]]).casefold()
            if all(t in text for t in terms):out.append(p)
        return out

    def in_project(self,kind):
        ref=self.ref()
        return [p for p in self.rows if p["kind"]==kind and p["workspace_id"]==ref.get("workspace_id")
                and project(p)==project(ref)]

    def listing(self):
        return self.mode=="list" or self.forced_list()

    def forced_list(self):
        return bool(self.find or self.filter_kind or self.only_alert or self.renaming or self.lane is not None)

    def validate_selection(self):
        hits=self.filtered()
        if not any(p["pane_id"]==self.picked for p in hits):
            self.picked=hits[0]["pane_id"] if hits else ""
        return hits

    def clear(self):
        self.subpage=None
        self.view=self.renaming=self.draft=self.query=self.filter_kind=self.msg=""
        self.find=self.only_alert=False
        self.lane=None
        self.first=self.guide_row=0
        self.validate_selection()
        self.dirty=True

    def shortcuts(self):
        opts=[]
        seen=set()
        for p in self.rows:
            loc=Path(project(p))
            if loc!=BASE and loc not in seen:
                opts.append((clean(loc.name or "/"),loc))
                seen.add(loc)
        return opts+[(n,path) for n,path in self.locations if path not in seen]

    def folders(self,path):
        path=Path(path)
        try:
            with os.scandir(path) as it:
                dirs=sorted((Path(e.path) for e in it if not e.name.startswith(".") and e.is_dir()),
                            key=lambda f:f.name.casefold())
        except OSError:
            self.notify("无法读取该目录，换一个文件夹试试");return
        self.clear()
        self.folder=path
        self.dirs=dirs
        self.dline=self.scroll=0
        self.view="dirs"

    def filtered_dirs(self):
        if not self.query:return self.dirs
        return [p for p in self.dirs if self.query.casefold() in p.name.casefold()]

    def open_project(self):
        destination=str(self.folder)
        existing=next((p for p in self.rows if project(p)==destination),None)
        if existing:
            self.choose(existing["pane_id"])
        else:
            res=api("workspace.create",cwd=destination,label=clean(self.folder.name)[:40] or "/",focus=True)
            self.switch(res["root_pane"]["pane_id"])

    def switch(self,pid):
        self.clear()
        self.picked=self.lastref=pid
        self.next=0
        self.handoff=time.monotonic()+.25

    def choose(self,pid):
        if pid:
            focus(pid)
            self.switch(pid)
        else:self.notify("还没有匹配的会话")

    def move(self,key):
        items=self.validate_selection()
        if not items:return
        step= -1 if key in ("left","up") else 1
        ids=[p["pane_id"] for p in items]
        navigation=getattr(self.last,"nav",None)
        if navigation and not self.listing():
            cols=[[pid for pid in lane if pid in ids] for lane in navigation]
            lanes=[i for i,lane in enumerate(cols) if lane]
            lane=next((i for i in lanes if self.picked in cols[i]),None)
            if lane is not None:
                here=cols[lane]
                index=here.index(self.picked)
                if key in ("left","right") and lane<3:
                    other=[i for i in lanes if i<3]
                    if len(other)>1:
                        nxt=other[(other.index(lane)+step)%len(other)]
                        self.picked=cols[nxt][min(index,len(cols[nxt])-1)]
                    elif cols[3]:self.picked=cols[3][0]
                    else:self.picked=here[(index+step)%len(here)]
                    return
                if lane==3:
                    if key in ("left","right") or len(lanes)==1:
                        self.picked=here[(index+step)%len(here)]
                    else:
                        dest=[i for i in lanes if i<3]
                        self.picked=cols[dest[min(index,len(dest)-1)]][-1 if step<0 else 0]
                    return
                if 0<=index+step<len(here):self.picked=here[index+step];return
                if cols[3]:self.picked=cols[3][min(lane,len(cols[3])-1)];return
                self.picked=here[(index+step)%len(here)];return
        self.picked=ids[(ids.index(self.picked)+step)%len(ids)]

    def begin_rename(self,pid):
        p=next((v for v in self.rows if v["pane_id"]==pid),None)
        if not p:self.notify("请选择要命名的会话");return
        self.clear()
        self.picked=self.renaming=pid
        self.rename_term=p.get("terminal_id")
        self.draft=clean(p.get("label") or "")

    def edit_text(self,key,typed=None):
        value=self.draft if self.renaming else self.query
        if typed is not None:
            value+="".join(c for c in typed if c.isprintable())
        elif key=="back":value=value[:-1]
        elif key=="clearline":value=""
        elif len(key)==1 and key.isprintable():value+=key
        else:return False
        if self.renaming:self.draft=value[:48]
        else:
            self.query=value[:80]
            self.first=self.scroll=self.dline=0
            self.picked=""
            if self.view!="dirs":self.validate_selection()
        self.dirty=True
        return True

    def folder_action(self,k):
        names=self.filtered_dirs()
        if k=="find":
            self.find=True;self.query="";self.scroll=self.dline=0
        elif k=="up":self.dline=max(0,self.dline-1)
        elif k=="down":self.dline=min(max(len(names)-1,0),self.dline+1)
        elif k in ("enter","right") and self.dline<len(names):self.folders(names[self.dline])
        elif k.startswith("dir:"):
            i=int(k[4:])
            if i<len(names):self.folders(names[i])
        elif k in ("back","left","parent"):self.folders(self.folder.parent)
        elif k in ("~","root"):self.folders(BASE)
        elif k in ("o","open_project"):self.open_project()
        elif k.startswith("place:"):
            i=int(k[6:])
            places=self.shortcuts()
            if i<len(places):self.folders(places[i][1])
        elif k=="/":self.folder_action("find")

    def start(self,k,forced):
        self.clear()
        self.refresh()
        kind=KEYS[k]
        if kind and not forced and len(self.in_project(kind))>1:
            self.filter_kind=kind
            self.picked=self.in_project(kind)[0]["pane_id"]
            self.notify("选中后按回车切换，Shift + "+k.upper()+" 另开会话")
            return
        self.notify("正在打开 "+NAMES.get(kind,"终端")+"…")
        self.draw()
        pid=launch(self.ref(),kind,forced)
        self.switch(pid)

    def act(self,k):
        if not k:return
        self.dirty=True
        if self.stale:
            self.next=0;return
        if not self.s:return
        # A printable, unambiguous back action avoids SSH terminal Escape timeouts.
        # It never steals characters from naming, filters or address entry.
        if k in ("q","Q") and not self.renaming and not self.find and not (isinstance(self.subpage,Remote) and self.subpage.stage=="manual"):
            if self.view or self.subpage or self.lane is not None or self.only_alert or self.filter_kind:
                k="esc"
        if self.subpage is not None:
            if self.last and (self.last.w<30 or self.last.h<7):
                if k=="esc":self.clear()
                return
            self.subpage.handle(k)
            return
        if k=="esc":
            if self.view=="dirs" and self.find:
                self.find=False;self.query="";self.dline=self.scroll=0
            elif self.renaming:self.renaming=self.draft=""
            else:self.clear()
            return
        if self.renaming:
            if k=="enter" or k=="save":
                if not self.draft.strip():
                    self.notify("请输入名称，Esc 取消");return
                target=current(snapshot(),self.renaming)
                if not self.rename_term or not target or home(target) or target.get("terminal_id")!=self.rename_term:
                    self.notify("原窗格已关闭或更换，按 Esc 取消");return
                api("pane.rename",pane_id=self.renaming,label=self.draft.strip())
                self.renaming=self.draft=""
                self.next=0
                self.notify("名称已保存",1.6)
            else:self.edit_text(k)
            return
        if self.view=="help":
            if k=="up":self.guide_row=max(0,self.guide_row-1)
            elif k=="down":self.guide_row+=1
            elif k in ("?","enter","help"):self.clear()
            return
        if self.find and self.edit_text(k):return
        if self.view=="dirs":self.folder_action(k);return
        if k in ("clear","esc"):self.clear()
        elif k in ("up","down","left","right"):self.move(k)
        elif k.startswith("pickrow:"):self.picked=k[8:]
        elif k.startswith("go:"):self.choose(k[3:])
        elif k=="enter":self.choose(self.picked)
        elif k.startswith("usage:"):
            self.show("accounts");self.subpage.selected=k.split(":",1)[1]
        elif k in ("i","iphone"):
            self.show("remote");self.subpage.choose("local")
        elif k in ("m","remote"):self.show("remote")
        elif k in ("u","accounts"):self.show("accounts")
        elif k in ("o","folders"):self.folders(project(self.ref()))
        elif k.startswith("place:"):self.folder_action(k)
        elif k in ("?","help"):self.clear();self.view="help"
        elif k in ("d","duo"):
            from mobile import splitpoint
            now_dual=self.last and splitpoint(self.last,self) is not None
            self.clear();self.mode="board"
            if self.last and self.last.w<54:self.duo="auto";self.notify("请展开或旋转屏幕",2)
            elif self.duo=="single":self.duo="auto";self.notify("自动布局",1.1)
            elif now_dual:self.duo="single";self.notify("单栏 · D 恢复自动布局",1.3)
            else:self.duo="dual";self.notify("双栏 · D 切单栏",1.3)
        elif k in ("v","toggle"):
            from mobile import phone_layout
            on_phone=self.last and phone_layout(self.last,self)
            was_list=self.listing()
            self.clear()
            if on_phone:
                if self.last and self.last.h>=18 and self.last.w>=66:
                    self.duo="board";self.mode="board"
                else:self.notify("收起键盘或旋转设备可显示看板",2)
            elif self.duo=="board":self.duo="auto";self.mode="board"
            else:self.mode="board" if was_list else "list"
        elif k in ("/","find"):
            self.clear();self.find=True
        elif k in ("alert","b"):
            was=self.only_alert;self.clear();self.only_alert=not was;self.validate_selection()
        elif k.startswith("lane:"):
            self.clear();self.lane=int(k[5:]);self.validate_selection()
        elif k in ("r","rename"):self.begin_rename(self.picked)
        elif k.startswith("edit:"):self.begin_rename(k[5:])
        elif k.startswith(("open:","force:")):self.start(k[-1],k.startswith("force:"))
        elif len(k)==1 and k.lower() in KEYS:self.start(k.lower(),k.isupper())
        elif k in ("j","k"):self.move("up" if k=="k" else "down")
        elif k in ("back","prev") and self.lastref:self.choose(self.lastref)
        elif k=="tab":
            hit=self.filtered()
            if hit:
                i=next((i for i,p in enumerate(hit) if p["pane_id"]==self.picked),0)
                self.picked=hit[(i+1)%len(hit)]["pane_id"]
        elif len(k)==1 and k in "123456789":
            index=int(k)-1
            hit=getattr(self.last,"numbers",[])
            if index<len(hit):self.choose(hit[index])

    def draw(self):
        cols,rows=os.get_terminal_size(0)
        page=layout(self,cols,rows)
        page.paint(self.last)
        self.last=page
        self.dirty=False

    def event(self,event):
        op,data=event
        if op=="stuck":self.notify("粘贴没有结束，按 Ctrl+C 取消");return
        if op=="cancel_paste":self.notify("已取消粘贴",1.5);return
        if op=="focus":
            self.next=0
            if data:self.last=None;self.dirty=True
            return
        if time.monotonic()<self.handoff:return
        if op=="paste":
            if isinstance(self.subpage,Remote) and self.subpage.stage=="manual":
                self.subpage.edit="".join(c for c in data.strip() if c.isprintable())[:276]
                self.dirty=True
                return
            if self.find or self.renaming:self.edit_text("",typed=data)
            return
        if op=="mouse":
            btn,x,y=data
            if btn in (64,65):
                self.act("up" if btn==64 else "down")
            elif btn==0 and self.last:
                self.act(self.last.click(x,y))
            return
        self.act(data)

    def run(self):
        saved=termios.tcgetattr(0)
        decoder=Decoder()
        def resize(*_):
            self.last=None;self.next=0;self.dirty=True
        # Wake select immediately on SIGWINCH even when Python restarts interrupted reads.
        wake_r,wake_w=os.pipe()
        os.set_blocking(wake_r,False);os.set_blocking(wake_w,False)
        oldfd=signal.set_wakeup_fd(wake_w)
        signal.signal(signal.SIGWINCH,resize)
        tty.setraw(0)
        try:
            sys.stdout.write(ESC+"?1049h"+ESC+"?25l"+ESC+"?7l"+ESC+"?1000h"+ESC+"?1006h"+ESC+"?1004h"+ESC+"?2004h")
            sys.stdout.flush()
            while True:
                if time.monotonic()>=self.next:
                    try:self.refresh()
                    except (DeskError,OSError,ValueError,KeyError) as e:
                        self.stale=True;self.error_count+=1
                        self.next=time.monotonic()+min(5,self.error_count)
                        self.notify("连接中断，正在重连 Herdr…",6)
                if self.msg and time.monotonic()>self.msg_until:
                    self.msg="";self.dirty=True
                if self.dirty:self.draw()
                deadline=self.next
                if self.msg:deadline=min(deadline,self.msg_until)
                if decoder.pending:deadline=min(deadline,decoder.deadline)
                ready=select.select([0,wake_r],[],[],max(.005,deadline-time.monotonic()))[0]
                if wake_r in ready:
                    os.read(wake_r,4096)
                    resize()
                    continue
                if 0 in ready:
                    raw=os.read(0,8192)
                    if not raw:break
                    events=decoder.feed(raw)
                elif decoder.pending:events=decoder.expire()
                else:events=[]
                for event in events:
                    try:self.event(event)
                    except (DeskError,OSError,ValueError,KeyError,IndexError) as e:
                        self.next=0
                        self.notify(ERRORS.get(str(e),"操作未完成，请查看目标标签或重试"))
        finally:
            try:
                sys.stdout.write(ESC+"?2004l"+ESC+"?1004l"+ESC+"?1006l"+ESC+"?1000l"+ESC+"?7h"+ESC+"?25h"+ESC+"?1049l")
                sys.stdout.flush()
            finally:
                signal.set_wakeup_fd(oldfd)
                os.close(wake_r);os.close(wake_w)
                termios.tcsetattr(0,termios.TCSADRAIN,saved)

class Decoder:
    """Incremental UTF-8, SGR mouse, focus, arrow keys and bracketed paste."""
    ansi=re.compile(r"^\x1b\[[0-?]*[ -/]*[@-~]")
    sgr=re.compile(r"^\x1b\[<(\d+);(\d+);(\d+)([Mm])$")
    translated={"\r":"enter","\n":"enter","\x7f":"back","\b":"back","\t":"tab","\x15":"clearline","\x03":"esc"}
    arrows={"A":"up","B":"down","C":"right","D":"left"}
    def __init__(self):
        self.buf=""
        self.utf=codecs.getincrementaldecoder("utf-8")("ignore")
        self.captured=None
        self.left=False
        self.recovered=False
        self.stuck=False
        self.deadline=0
    @property
    def pending(self):return not self.stuck and (bool(self.buf) or self.captured is not None)
    def pasting(self):
        return self.captured is not None or len(self.buf)>=2 and (ESC+"200~").startswith(self.buf)
    def expire(self):
        if time.monotonic()<self.deadline:return []
        if self.pasting():
            self.stuck=True
            return [("stuck",None)]
        lone=self.buf=="\x1b";self.buf=""
        self.left=lone
        return [("key","esc")] if lone else []
    def feed(self,raw):
        if self.stuck and raw==b"\x03":
            self.captured=None;self.buf="";self.stuck=self.recovered=False;self.utf.reset()
            return [("cancel_paste",None)]
        if self.left and raw.startswith(b"["):self.buf="\x1b";self.recovered=True
        self.left=False
        self.buf+=self.utf.decode(raw)
        self.deadline=time.monotonic()+.015
        out=[]
        while self.buf:
            if self.captured is not None:
                end=self.buf.find(ESC+"201~")
                if end<0:
                    if len(self.buf)>6:
                        self.captured=(self.captured+self.buf[:-6])[:256]
                        self.buf=self.buf[-6:]
                    break
                # The expired Escape may already have dismissed a text editor.
                if not self.stuck and not self.recovered:out.append(("paste",(self.captured+self.buf[:end])[:256]))
                self.stuck=self.recovered=False
                self.buf=self.buf[end+6:];self.captured=None;continue
            if not self.buf.startswith("\x1b"):
                k,self.buf=self.buf[0],self.buf[1:]
                out.append(("key",self.translated.get(k,k)));continue
            if len(self.buf)<2:break
            if self.buf.startswith(ESC):
                seq=self.ansi.match(self.buf)
                if not seq:
                    if len(self.buf)>128:self.buf=""
                    break
                token=seq.group()
                self.buf=self.buf[len(token):]
                if token==ESC+"200~":self.captured="";continue
                self.recovered=False
                m=self.sgr.match(token)
                if m and m[4]=="M":
                    out.append(("mouse",(int(m[1]),int(m[2])-1,int(m[3])-1)))
                elif token in (ESC+"I",ESC+"O"):out.append(("focus",token[-1]=="I"))
                elif token in (ESC+"5~",ESC+"6~"):out.append(("key","pageup" if token==ESC+"5~" else "pagedown"))
                elif token[-1] in self.arrows:out.append(("key",self.arrows[token[-1]]))
                continue
            if self.buf.startswith("\x1bO"):
                if len(self.buf)<3:break
                seq,self.buf=self.buf[2],self.buf[3:]
                if seq in self.arrows:out.append(("key",self.arrows[seq]))
                continue
            if self.buf[1]=="\x1b":
                self.buf=self.buf[1:];out.append(("key","esc"))
            else:self.buf=self.buf[2:]
        if self.pasting():self.deadline=time.monotonic()+2
        else:self.stuck=self.recovered=False
        return out

def main(arg):
    if arg=="page" and PANE and os.isatty(0):
        Desk().run()
    elif arg in NAMES:
        s=snapshot()
        ref=current(s,os.environ.get("HERDR_ACTIVE_PANE_ID"))
        if ref and home(ref):
            ref=current(s,(ref.get("tokens") or {}).get("hd_ref")) or ref
        if ref:launch(ref,arg)
    elif arg in ("remote","accounts"):
        from secrets import token_hex
        hid=open_home()
        api("pane.report_metadata",pane_id=hid,source="local.desk.nav",ttl_ms=7000,
            tokens={"hd_page_request":arg+"."+token_hex(5)})
    elif arg=="link":run_link()
    elif arg=="home":open_home()
    else:raise SystemExit("Herdr TUI: home | codex | claude | agy")
if __name__=="__main__":
    main(sys.argv[1] if len(sys.argv)>1 else "home")
