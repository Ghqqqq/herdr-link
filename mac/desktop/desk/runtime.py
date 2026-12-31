"""Herdr 0.9.x API adapter for a local, first-class terminal tab.

State words are those of docs/interaction.md. `raw` keeps Herdr's own word,
because the control panel (HerdrPanel.app) reads it from the hd_state token.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import socket
import stat
import subprocess
import sys
import threading
import time
import unicodedata as ud

import conversations
from hands import Late, read_folder

ROOT = Path(__file__).resolve().parent
BASE = Path.home()
SOCK = os.getenv("HERDR_SOCKET_PATH") or str(BASE / ".config/herdr/herdr.sock")
PANE = os.getenv("HERDR_PANE_ID", "")
MARK = "Herdr · 首页"
NAMES = {"codex":"Codex", "claude":"Claude Code", "agy":"Antigravity"}
KEYS = {"c":"codex", "a":"claude", "g":"agy", "t":""}
ALIASES = {"antigravity-cli":"agy", "antigravity_cli":"agy", "antigravity":"agy", "claude-code":"claude"}
LABELS = dict(needs_you="等你确认", working="进行中", done="已完成", idle="空闲",
              stopped="已停止", shell="终端")
OUTCOMES = dict(failed="没做完", stopped="已停止", limit="额度用完")
STATES = dict(blocked="needs_you", working="working", booting="working", done="done", idle="idle",
              unknown="idle", stopped="stopped", background="stopped", shell="shell")
RANK = ["blocked","stopped","done","working","booting","background","idle","unknown","shell"]
APP = "local.desk"
LIMIT = 2               # seconds for one request
LINE = 8_388_608        # longest message that is accepted from Herdr

def clean(text):
    """One line. What a terminal cannot show is left to glyphs.py, only controls become spaces."""
    return "".join(" " if ud.category(c) in ("Cc","Zl","Zp","Cn","Cs","Co") else c for c in str(text)).strip()

def norm(name):
    key=(name or "").lower()
    return ALIASES.get(key,key)

def live(p):
    tokens=p.get("tokens") or {}
    if (p.get("agent") or p.get("launch_pending") or tokens.get("hd_live")!="1"
            or not p.get("terminal_id") or tokens.get("hd_live_own")!=p["terminal_id"]):
        return False
    if "hd_live_at" not in tokens:
        if (p.get("terminal_title_stripped") or p.get("terminal_title"))!="Fugato Live":return False
        try:
            # Only the server already running at install can have a pre-update page.
            installed=(Path(SOCK).parent/"desk/live.py").stat().st_ctime
            return os.stat(SOCK).st_birthtime<installed and 0<=time.time()-installed<86400
        except OSError:return False
    stamp=tokens["hd_live_at"]
    return isinstance(stamp,str) and bool(re.fullmatch("[0-9]{1,12}",stamp)) and 0<=int(time.time())-int(stamp)<75

def _companions(s):
    import live_window
    pages=live_window.scan(s,live_window.records())
    s["panes"]=[p for p in s["panes"] if p.get("pane_id") not in pages]

def resolve(s):
    """The agent of every pane, from the pane or from Herdr's list of agents, as mac/bridge/herdr.py finds it.
    said keeps the words of the pane itself, to compare them with later events."""
    agents={a.get("pane_id"):a for a in s.get("agents") or [] if isinstance(a,dict)}
    for p in s["panes"]:
        a=agents.get(p.get("pane_id"),{})
        if a.get("terminal_id",p.get("terminal_id"))!=p.get("terminal_id"):a={}
        p.setdefault("said",{k:p.get(k) for k in SAID})
        p["agent"]=p.get("agent") or a.get("agent")
        p["agent_status"]=a.get("agent_status",p.get("agent_status","unknown"))
        p["launch_pending"]=a.get("launch_pending",p.get("launch_pending",False))
        p["agent_session"]=p.get("desk_session") or a.get("agent_session") or p.get("agent_session")
        if a.get("foreground_process_group_id"):
            p["foreground_process_group_id"]=a["foreground_process_group_id"]
        p["key"]=recipient(p)
    return s


_probes = ThreadPoolExecutor(4, "handoff")
_priority = ()


def verified(s, book=None, owner=None):
    """Replace Herdr's reference only with a provider's word for this foreground group."""
    global _priority
    if book is None:
        book=conversations.read(SOCK)
    if not book:
        if owner is None:
            _priority=()
        return s
    until=time.monotonic()+.4
    candidates={}
    for p in s["panes"]:
        pid, tid=p.get("pane_id"),p.get("terminal_id")
        row=book.get(tid)
        if not row or owner is not None and pid!=owner:
            continue
        pane,kind,group,sid=row
        if (pane,kind)!=(pid,norm(p.get("agent"))):
            continue
        p["desk_pending"]=True
        if not sid or p.get("launch_pending") or p.get("agent_status")=="stopped":
            continue
        if p.get("foreground_process_group_id") in (None,group):
            candidates[tid]=(p,pid,group,sid)

    def probe(pid):
        left=until-time.monotonic()
        if left<=0:
            return
        try:
            info=api("pane.process_info",pane_id=pid,timeout=left)["process_info"]
            if time.monotonic()<=until:
                return info
        except (OSError,DeskError,ValueError,KeyError,AttributeError):
            return

    def accept(tid, info):
        p,pid,group,sid=candidates[tid]
        if not isinstance(info,dict):
            return
        current=info.get("foreground_process_group_id")
        if (info.get("pane_id",pid)==pid and info.get("terminal_id",tid)==tid
                and type(current) is int and current==group and current!=info.get("shell_pid")):
            p["desk_session"]=p["agent_session"]=dict(kind="id",value=sid)
            p["key"]=recipient(p)
            p["desk_pending"]=False

    if len(candidates)<=1:
        if owner is None:
            _priority=()
        for tid,(_,pid,_,_) in candidates.items():
            accept(tid,probe(pid))
        return s
    # Only this thread may change the snapshot. A late probe cannot
    # grant a handoff after its deadline or in the next snapshot.
    order=list(dict.fromkeys([tid for tid in _priority if tid in candidates]+list(candidates)))
    running={}
    index=0
    while time.monotonic()<until:
        while index<len(order) and len(running)<4:
            tid=order[index]
            running[_probes.submit(probe,candidates[tid][1])]=tid
            index+=1
        if not running:
            break
        done,_=wait(running,timeout=max(0,until-time.monotonic()),return_when=FIRST_COMPLETED)
        if not done:
            break
        for job in done:
            accept(running.pop(job),job.result())
    for job in running:
        job.cancel()
    # Untried rows first, then those still waiting when the budget ran out.
    _priority=tuple(order[index:]+[tid for tid in order[:index] if candidates[tid][0]["desk_pending"]])
    return s

SAID=("terminal_id","agent","agent_session","agent_status","cwd","foreground_cwd","label","workspace_id","tab_id")

def recipient(p):
    """Who gets an answer: this terminal in this pane with this agent and this conversation. The same digest
    as the bridge's key of a card (recipient in mac/bridge/herdr.py, digest in arbiter.py)."""
    name=norm(p.get("agent"))
    ref=p.get("agent_session")
    ref=ref if isinstance(ref,dict) else {}
    who=(p.get("terminal_id"),p.get("pane_id"),name if name in NAMES else "shell",bool(name and name not in (*NAMES,"shell")),
         ref.get("kind"),ref.get("value"))
    return hashlib.sha256(json.dumps(who,ensure_ascii=False,separators=(",",":")).encode("utf-8","replace")).hexdigest()

def named(p):
    """Whether Herdr knows which conversation is in this pane."""
    ref=p.get("agent_session")
    return isinstance(ref,dict) and bool(ref.get("value"))

def home(p):
    # A label alone can be given to any pane, so it does not turn an assistant into the home.
    return (p.get("tokens") or {}).get("hd_home")=="1" or (p.get("label")==MARK and not p.get("agent"))

def project(p):
    value=p.get("foreground_cwd") or p.get("cwd") or str(BASE)
    return os.path.normpath(value) if value.startswith("/") else str(BASE)

def compact(value):
    value=str(value)
    if value==str(BASE):return "~"
    if value.startswith(str(BASE)+"/"):return "~"+value[len(str(BASE)):]
    return value

def display_dir(value):
    value=compact(value)
    return "主目录" if value=="~" else clean(Path(value).name or "/")

def same_folder(name,path):
    """Whether the bridge's short name of a folder fits this path: the last part, at most 58 characters. What
    it has hidden there can be anything, but then the rest has to be there and has to fit."""
    bare=lambda text:"".join(c for c in text if c.isprintable())
    mine=bare(Path(compact(path)).name)
    parts=bare(str(name or "")).split("[已隐藏]")
    if len(parts)==1:return mine[:58]==parts[0]
    return any(parts) and len(str(name))<58 and bool(re.fullmatch(".+".join(map(re.escape,parts)),mine))

def tell_apart(path,others):
    """As much of the end of a path as sets it apart from the others that end alike."""
    parts=lambda value:compact(value).split("/")
    mine=parts(path)
    for n in range(2,len(mine)):
        if all(other==path or parts(other)[-n:]!=mine[-n:] for other in others):return clean("/".join(mine[-n:]))
    return clean("/".join(mine))

class DeskError(Exception):
    pass

def api(method,*,timeout=None,**params):
    """One request. The time limit holds for all of it, however slowly the answer drips in."""
    end=time.monotonic()+(timeout if timeout is not None else 10 if method=="agent.start" else LIMIT)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        def left():
            rest=end-time.monotonic()
            if rest<=0:raise TimeoutError("late")
            s.settimeout(rest)
        left()
        s.connect(SOCK)
        left()
        s.sendall((json.dumps({"id":"desk-"+str(os.getpid()),"method":method,"params":params})+"\n").encode())
        data=bytearray()
        while not data.endswith(b"\n"):
            left()
            chunk=s.recv(262144)
            if not chunk or len(data)>LINE:raise OSError("cut")
            data+=chunk
    obj=json.loads(data)
    if not isinstance(obj,dict):raise ValueError("shape")
    if obj.get("error"):
        raise DeskError(obj["error"].get("code","failed") if isinstance(obj["error"],dict) else "failed")
    return obj["result"]

def snapshot():
    s=api("session.snapshot")["snapshot"]
    if not all(isinstance(s.get(k),list) and all(isinstance(x,dict) for x in s[k]) for k in ("panes","tabs","workspaces")):
        raise ValueError("shape")
    verified(resolve(s))
    _companions(s)
    return s

def look():
    """Which panes exist and where the user is, with the time at which this was asked."""
    asked=time.monotonic()
    return asked,snapshot()

def list_folder(path):
    """Visible folders in path, or in the nearest folder above it that still exists."""
    path=Path(path)
    while not path.is_dir() and path!=path.parent:path=path.parent
    with os.scandir(path) as it:
        dirs=[Path(e.path) for e in it if not e.name.startswith(".") and e.is_dir()]
    return path,sorted(dirs,key=lambda f:f.name.casefold())

def usual_folders():
    return [(name,path) for name,path in (("主目录",BASE),("桌面",BASE/"Desktop"),("文稿",BASE/"Documents"),
            ("下载",BASE/"Downloads"),("Codex",BASE/"Documents"/"Codex")) if path.is_dir()]

def focus(pid):
    api("pane.focus",pane_id=pid)

class Watch:
    """Herdr's own events, so that nothing has to be polled while nothing happens.

    Kinds: "focus" when a pane, tab or workspace was opened, "page" when this
    pane was asked to show a page, "change" for the rest.
    """
    KINDS=("pane.focused","tab.focused","workspace.focused","pane.created","pane.closed","pane.exited",
           "pane.moved","pane.updated","pane.agent_detected","tab.created","tab.closed","tab.renamed",
           "tab.moved","workspace.created","workspace.closed","workspace.renamed","workspace.moved")

    def __init__(self):
        self.buf=b""
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        end=time.monotonic()+LIMIT      # for all of it, however slowly the answer drips in
        def left():
            rest=end-time.monotonic()
            if rest<=0:raise TimeoutError("late")
            self.sock.settimeout(rest)
        try:
            left()
            self.sock.connect(SOCK)
            subs=[{"type":k} for k in self.KINDS]
            left()
            self.sock.sendall((json.dumps({"id":"desk-watch","method":"events.subscribe",
                                           "params":{"subscriptions":subs}})+"\n").encode())
            while b"\n" not in self.buf:
                left()
                chunk=self.sock.recv(65536)
                if not chunk or len(self.buf)>LINE:raise OSError("closed")
                self.buf+=chunk
            line,self.buf=self.buf.split(b"\n",1)
            if (json.loads(line).get("result") or {}).get("type")!="subscription_started":raise OSError("refused")
            self.sock.setblocking(False)
        except (OSError,ValueError):
            self.close()
            raise OSError("no events") from None

    def fileno(self):return self.sock.fileno()

    def read(self):
        """Kinds of news since the last call, what was said about single panes (None: about any of them),
        and the pane that was opened last. Raises OSError when Herdr is gone or its stream cannot be
        trusted any more: then only a new subscription and a new snapshot help."""
        news,panes,opened=set(),[],None
        while True:
            *lines,self.buf=self.buf.split(b"\n")      # some may have come with the acknowledgement
            for line in lines:
                if not line.strip():continue
                try:event=json.loads(line)
                except ValueError:raise OSError("protocol") from None
                if not isinstance(event,dict) or "error" in event:raise OSError("protocol")
                name=str(event.get("event",""))
                if "events_lost" in (name,event.get("type")):raise OSError("lost")
                data=event.get("data")
                data=data if isinstance(data,dict) else {}
                if name.endswith("_focused"):
                    news.add("focus")
                    if name=="pane_focused" and isinstance(data.get("pane_id"),str):opened=data["pane_id"]
                elif name=="pane_updated":
                    pane=data.get("pane")
                    if not isinstance(pane,dict):raise OSError("protocol")
                    if pane.get("pane_id")!=PANE:panes.append(pane)
                    elif isinstance(pane.get("tokens"),dict) and pane["tokens"].get("hd_page_request"):news.add("page")
                else:
                    news.add("change")
                    pid=data.get("pane_id") or (data.get("pane") if isinstance(data.get("pane"),dict) else {}).get("pane_id")
                    panes.append({"pane_id":pid} if isinstance(pid,str) else None)
            if len(self.buf)>LINE:raise OSError("protocol")
            try:chunk=self.sock.recv(262144)
            except BlockingIOError:return news,panes,opened
            if not chunk:raise OSError("closed")
            self.buf+=chunk

    def close(self):self.sock.close()

def current(s,pid=None):
    pid=pid or s.get("focused_pane_id")
    return next((p for p in s["panes"] if p["pane_id"]==pid),None)

def reference(s):
    """Workspace for a launch. Input always uses the real focus in current()."""
    return current(s,s.get("companions",{}).get(s.get("focused_pane_id")))

def home_pane(s):
    return next((p for p in s["panes"] if home(p)),None)

def open_home(replace_id=None,refocus=True):
    """Preserve regular terminals. Use an isolated ZDOTDIR just for the new home tab."""
    with (ROOT/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        s=snapshot()
        old=home_pane(s)
        if old and old["pane_id"]!=replace_id:
            if refocus:focus(old["pane_id"])
            return old["pane_id"]
        ref=old or reference(s)
        if not ref:raise DeskError("no_workspace")
        created=api("tab.create", workspace_id=ref["workspace_id"], label="首页",focus=False,
                    cwd=project(ref),env={"ZDOTDIR":str(ROOT),"HDESK_BOOT":"1"})
        tid=created["tab"]["tab_id"]
        pid=created["root_pane"]["pane_id"]
        for _ in range(60):
            time.sleep(.1)
            check=snapshot()
            p=current(check,pid)
            if not p:break
            if (p.get("tokens") or {}).get("hd_version")=="2":
                api("pane.rename",pane_id=pid,label=MARK)
                api("tab.move",tab_id=tid,insert_index=0)
                if refocus:focus(pid)
                return pid
        raise DeskError("not_started")

def matching(s,ref,kind):
    return [p for p in s["panes"] if not home(p) and norm(p.get("agent"))==kind
            and p["workspace_id"]==ref["workspace_id"] and project(p)==project(ref)]

def _start_assistant(kind,access,opts,engine):
    # The packaged desk owns a complete copy of the bridge. In a checkout
    # it lives beside desktop instead. Hand over creation too, so there is
    # no gap between tab.create and the shared lock on the new terminal.
    bridge=ROOT/"bridge"
    if os.getenv("HERDR_DESK_BRIDGE"):
        bridge=Path(os.environ["HERDR_DESK_BRIDGE"]).expanduser()
    elif not bridge.is_dir() and ROOT.parent.name=="desktop":
        bridge=ROOT.parents[1]/"bridge"
    child=subprocess.Popen([sys.executable,"-I","-B",str(bridge/"desk_launch.py")],
                           start_new_session=True,env=dict(os.environ,HERDR_SOCKET_PATH=SOCK),
                           stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    # Reap in a long-running home, but never wait for a question on exit.
    threading.Thread(target=child.wait,daemon=True).start()
    with child.stdout,child.stdin:
        child.stdin.write((json.dumps(dict(kind=kind,access=access,options=opts,**engine))+"\n").encode())
        child.stdin.close()
        if not select.select([child.stdout],[],[],26)[0]:raise DeskError("shell_timeout")
        reply=json.loads(child.stdout.readline(4096) or "{}")
    if not reply.get("pane_id"):raise DeskError(reply.get("error","not_started"))
    return reply["pane_id"]

def launch(ref,kind,force=False,place=None,access="full",**engine):
    """Return to a session of this kind in the same folder, or open a new one there.

    place: another folder. Without a session in it, it gets a workspace of its own.
    engine: model and effort, when the user has chosen them.
    """
    if kind and kind not in NAMES:raise DeskError("kind")
    if kind and access not in ("full","ask"):raise DeskError("invalid")
    with (ROOT/"launch.lock").open("a+") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise DeskError("already_starting")
        s=snapshot()
        source=current(s,ref["pane_id"])
        if not source or source.get("terminal_id")!=ref.get("terminal_id"):raise DeskError("pane_gone")
        ref=source
        if place and project(ref)!=place:
            near=[p for p in s["panes"] if not home(p) and project(p)==place]
            ref=next((p for p in near if p["workspace_id"]==ref["workspace_id"]),near[0] if near else None)
        # One-shot invocations share this lock. Remember only the new panes
        # whose agents Herdr has not identified yet, for at most 20 seconds.
        if kind:
            lock.seek(0)
            now=time.time()
            try:
                saved=json.loads(lock.read(65536) or "{}")
                pending={pid:(key,until) for pid,(key,until) in saved.items()
                         if now<until<=now+20 and (p:=current(s,pid)) and not p.get("agent")}
            except (ValueError,TypeError,AttributeError,RecursionError):
                pending={}  # A previous launcher may have stopped mid-write.
            def save():
                lock.seek(0)
                lock.truncate()
                json.dump(pending,lock)
            save()
            key=hashlib.sha256(json.dumps([str(SOCK),kind,project(ref) if ref else str(place)]).encode()).hexdigest()
        if kind and ref and not force:
            hits=matching(s,ref,kind)
            if hits:
                best=min(hits,key=lambda item:RANK.index(task_state(item)))
                focus(best["pane_id"])
                return best["pane_id"]
            for pid,(waiting,_) in pending.items():
                p=current(s,pid)
                if waiting==key and p["workspace_id"]==ref["workspace_id"] and project(p)==project(ref):
                    focus(pid)
                    return pid
        if ref:
            opts=dict(workspace_id=ref["workspace_id"],focus=True,cwd=project(ref))
            if kind:opts["label"]=NAMES[kind]
        else:
            try:
                info=read_folder(Path(place),os.stat,place).result(.5)
            except (FileNotFoundError,NotADirectoryError):
                raise DeskError("folder_gone")
            except PermissionError:
                raise DeskError("denied")
            except (Late,OSError):
                raise DeskError("waiting")
            if not stat.S_ISDIR(info.st_mode):raise DeskError("folder_gone")
            opts=dict(cwd=str(place),label=clean(Path(place).name)[:40] or "/",focus=True)
        if kind:
            pid=_start_assistant(kind,access,opts,engine)
            pending[pid]=(key,time.time()+20)
            save()
            return pid
        return api("tab.create" if ref else "workspace.create",**opts)["root_pane"]["pane_id"]

def quick_state(p):
    """Herdr's own word, without looking at processes."""
    if not norm(p.get("agent")):return "shell"
    if p.get("launch_pending"):return "booting"
    state=p.get("agent_status","unknown")
    return state if state in STATES else "unknown"

def task_state(p):
    key=norm(p.get("agent"))
    if not key:return "shell"
    state=p.get("agent_status","unknown")
    if state not in STATES:state="unknown"
    if p.get("launch_pending"):return "booting"
    if key not in NAMES:return state
    try:
        info=api("pane.process_info",pane_id=p["pane_id"])["process_info"]
        sh=info.get("shell_pid")
        if not sh or info.get("foreground_process_group_id")!=sh:return state
        # Only look at process names and state on its own tty, never at arguments or conversations.
        dev=(info.get("tty") or "").split("/")[-1]
        if not dev:
            dev=subprocess.check_output(["/bin/ps","-p",str(sh),"-o","tty="],text=True,timeout=.35,
                                        stderr=subprocess.DEVNULL).strip().split("/")[-1]
        if re.fullmatch("s[0-9]+",dev):dev="tty"+dev
        if not re.fullmatch("ttys?[0-9A-Za-z]+",dev):return state
        ps=subprocess.run(["/bin/ps","-t",dev,"-o","ppid=,stat=,comm="],capture_output=True,timeout=.4,text=True)
        for line in ps.stdout.splitlines():
            f=line.split(None,2)
            if len(f)!=3 or f[0]!=str(sh):continue
            proc=Path(f[2]).name.lower()
            if proc in (key,key+".exe") or (key=="codex" and proc=="node"):
                return "stopped" if f[1].startswith("T") else "background"
    except (DeskError,OSError,subprocess.SubprocessError,ValueError,AttributeError):pass
    return state

def collect(s,look=task_state):
    """All panes but the home. The bridge adds what they are about, when it is there."""
    resolve(s)
    groups={w["workspace_id"]:w["label"] for w in s["workspaces"]}
    tabs={t["tab_id"]:t["label"] for t in s["tabs"]}
    out=[]
    for place,p in enumerate(s["panes"]):
        pid=p["pane_id"]
        p["order"]=place
        if home(p) or pid==PANE or "companions" not in s and live(p):continue
        key=norm(p.get("agent"))
        p["raw"]=look(p)
        p["state"]=STATES[p["raw"]]
        p["kind"]=key if key in NAMES else ""
        p["other"]=clean(p["agent"]) if key and key not in NAMES else ""
        tab=clean(tabs.get(p["tab_id"],""))
        title=clean(p.get("label") or "")
        if not title and tab and not tab.isdigit() and tab not in NAMES.values():title=tab
        # Claude Code and Antigravity name their task in the terminal title.
        task=clean(p.get("terminal_title_stripped") or "")
        if key=="agy":task=task.partition(" · ")[2]
        task=task if key in ("claude","agy") and task not in NAMES.values() else ""
        p["desk_title"]=title or task or NAMES.get(key) or p["other"] or "终端"
        p["named"]=bool(title)
        p["folder"]=display_dir(project(p))
        p["project"]=project(p)
        p["space"]=clean(groups.get(p["workspace_id"],""))
        p["tab_label"]=tab
        out.append(p)
    return sorted(out,key=lambda p:RANK.index(p["raw"]))

def word(p):
    """The state of a session in the words of the screen. A question is not a request to confirm."""
    if p.get("outcome"):return OUTCOMES[p["outcome"]]
    if p["state"]=="needs_you" and p.get("optional"):return "可晚点答"
    if p["state"]=="needs_you" and p.get("prompt") and p["prompt"]["kind"] in ("choice","text"):return "问你"
    return LABELS[p["state"]]

def report(s,items,ref=None):
    """What the sidebar and the control panel should know: (kind, id) -> parameters. The home comes
    first, because others wait for its mark."""
    plan={}
    def put(kind,ident,**params):plan[kind,ident]=params
    if PANE:
        put("pane",PANE,tokens={"hd_home":"1","hd_version":"2","hd_ref":ref})
    for p in items:
        name=NAMES.get(p["kind"]) or p["other"]
        if not name:continue
        st=p["state"]
        native=STATES.get(p.get("agent_status"),"idle")
        words=dict(blocked="needs_you",working="working",done="done",idle="idle",unknown="idle")
        # A session whose workers are busy, or a stopped one, says so in every state of its own.
        labels={k:word(p) if st!=native or v==st else LABELS[v] for k,v in words.items()}
        folder=p["folder"]
        if p["desk_title"]!=name:folder=p["desk_title"]
        note=(p.get("asks") or "点开看它在问什么" if st=="needs_you" else "输入 fg 回到前台" if st=="stopped"
              else "有新结果" if p.get("unread") else None)
        put("pane",p["pane_id"],agent=p["agent"],state_labels=labels,display_agent=name,
            tokens={"hd_kind":name,"hd_tip":note and note[:36],"hd_folder":folder[:36],"hd_state":p["raw"]})
    for w in s["workspaces"]:
        wid=w["workspace_id"]
        group=[p for p in items if p["workspace_id"]==wid]
        count=lambda *ks:sum(p["state"] in ks for p in group)
        stats="  ".join(f"{n} {t}" for n,t in ((len(group)-count("shell"),"个助手"),(count("shell"),"个终端")) if n) or "空"
        need=count("needs_you")
        info="  ".join(f"{count(k)} {text}" for k,text in (("working","个进行中"),("done","个已完成")) if count(k))
        # One line for the sidebar, with room for two parts. What runs comes before terminals that are open.
        first,*more=stats.split("  ")
        if count("working"):more=[f"{count('working')} 个在跑"]
        line="，".join([first,*more])
        put("workspace",wid,tokens={"hd_line":line,"hd_info":stats,"hd_alert":f"{need} 件事等你" if need else None,
             "hd_run":info or None,"hd_home_hint":"⌃B  ↵  首页" if w.get("focused") else None})
    return plan

class Publisher:
    """Sends a report, on the background thread. Herdr forgets it after 75 seconds."""
    def __init__(self):
        self.sent={}
        self.epoch=0            # raised by the loop when Herdr was away and may have lost everything
        self.known=0

    def push(self,plan,budget=1.2):
        """True when something is left for the next turn, so that nothing else has to wait for long."""
        if self.known!=self.epoch:
            self.known=self.epoch
            self.sent.clear()
        end=time.monotonic()+budget
        for (kind,ident),params in plan.items():
            before=self.sent.get((kind,ident))
            if before and before[0]==params and time.monotonic()-before[1]<50:continue
            if time.monotonic()>=end:return True
            try:api(kind+".report_metadata",**{kind+"_id":ident},source=APP,ttl_ms=75000,**params)
            except DeskError:continue       # this pane is gone
            self.sent[kind,ident]=(params,time.monotonic())
        for key in [k for k in self.sent if k not in plan]:del self.sent[key]
        return False
