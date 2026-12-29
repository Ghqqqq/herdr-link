"""Herdr 0.9.x API adapter for a local, first-class terminal tab."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import threading
import time
import unicodedata as ud

HANDHELD = os.environ.get("HERDR_HANDHELD")=="1"
ROOT = Path.home()/".config/herdr/desk" if HANDHELD else Path(__file__).resolve().parent
BASE = Path.home()
SOCK = os.getenv("HERDR_SOCKET_PATH") or str(BASE / ".config/herdr/herdr.sock")
PANE = os.getenv("HERDR_PANE_ID", "")
MARK = "Herdr · 首页"
NAMES = {"codex":"Codex", "claude":"Claude Code", "agy":"Antigravity"}
KEYS = {"c":"codex", "a":"claude", "g":"agy", "t":""}
ALIASES = {"antigravity-cli":"agy", "antigravity_cli":"agy", "antigravity":"agy", "claude-code":"claude"}
LABELS = dict(blocked="待确认", working="运行中", done="已完成", idle="空闲", unknown="待识别",
              stopped="已暂停", background="在后台", shell="终端", booting="启动中")
RANK = ["blocked","stopped","done","working","booting","background","idle","unknown","shell"]
APP = "local.desk"

def clean(text):
    return "".join(c if not ud.category(c).startswith("C") else " " for c in str(text)).strip()

def norm(name):
    key=(name or "").lower()
    return ALIASES.get(key,key)

def home(p):
    return (p.get("tokens") or {}).get("hd_home") == "1" or p.get("label")==MARK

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

class DeskError(Exception):
    pass

def api(method,**params):
    if HANDHELD and method in ("tab.create","workspace.create"):
        params["focus"]=False
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(10 if method=="agent.start" else 2)
        s.connect(SOCK)
        s.sendall((json.dumps({"id":"desk-"+str(os.getpid()),"method":method,"params":params})+"\n").encode())
        with s.makefile("rb") as fp:
            obj=json.loads(fp.readline(8_388_608))
    if obj.get("error"):
        raise DeskError(obj["error"].get("code","failed"))
    return obj["result"]

def live(p,agent=None):
    tokens=p.get("tokens") or {}
    agent=agent or {}
    if (p.get("agent") or p.get("launch_pending") or agent.get("agent") or agent.get("launch_pending")
            or tokens.get("hd_live")!="1" or not p.get("terminal_id") or tokens.get("hd_live_own")!=p["terminal_id"]):
        return False
    if "hd_live_at" not in tokens:
        if (p.get("terminal_title_stripped") or p.get("terminal_title"))!="Fugato Live":return False
        try:
            installed=(Path(SOCK).parent/"desk/live.py").stat().st_ctime
            return os.stat(SOCK).st_birthtime<installed and 0<=time.time()-installed<86400
        except OSError:return False
    stamp=tokens["hd_live_at"]
    return isinstance(stamp,str) and bool(re.fullmatch("[0-9]{1,12}",stamp)) and 0<=int(time.time())-int(stamp)<75

def _companions(s):
    panes=s["panes"]
    agents={a["pane_id"]:a for a in s.get("agents",[])}
    pages={p["pane_id"] for p in panes if live(p,agents.get(p["pane_id"]))}
    s["panes"]=[p for p in panes if p["pane_id"] not in pages]
    owners={p["pane_id"]:p.get("terminal_id") for p in s["panes"]}
    s["companions"]={}
    for p in panes:
        if p["pane_id"] in pages:
            owner=p["tokens"].get("hd_live_for")
            if owners.get(owner) and owners[owner]==p["tokens"].get("hd_live_tid"):
                s["companions"][p["pane_id"]]=owner

def snapshot():
    s=api("session.snapshot")["snapshot"]
    _companions(s)
    return s

def focus(pid):
    api("pane.focus",pane_id=pid)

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

def launch(ref,kind,force=False):
    if kind and kind not in NAMES:raise DeskError("kind")
    with (ROOT/"launch.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise DeskError("already_starting")
        s=snapshot()
        if not current(s,ref["pane_id"]):raise DeskError("pane_gone")
        ref=current(s,ref["pane_id"])
        if kind and not force:
            hits=matching(s,ref,kind)
            if hits:
                best=min(hits,key=lambda item:RANK.index(task_state(item)))
                if not HANDHELD:focus(best["pane_id"])
                return best["pane_id"]
        opts=dict(workspace_id=ref["workspace_id"],focus=True,cwd=project(ref))
        if kind:opts["label"]=NAMES[kind]
        spawned=api("tab.create",**opts)["root_pane"]
        pid=spawned["pane_id"]
        if not kind:return pid
        name=kind+"-"+secrets.token_hex(3)
        for attempt in range(19 if HANDHELD else 13):
            time.sleep((.07,.1,.14,.17)[min(attempt,3)] if HANDHELD else (.38 if attempt==0 else .23))
            try:
                # Only Herdr's guarded agent.start can start the requested CLI.
                # No shell strings, synthetic keystrokes or prompts go into a user pane.
                api("agent.start",name=name,kind=kind,pane_id=pid,timeout_ms=7000)
                return pid
            except DeskError as e:
                if str(e)!="agent_pane_busy":raise
        raise DeskError("shell_timeout")

def quick_state(p):
    key=norm(p.get("agent"))
    if not key:return "shell"
    state=p.get("agent_status","unknown")
    if state not in LABELS:state="unknown"
    if p.get("launch_pending"):return "booting"
    return state

def task_state(p):
    key=norm(p.get("agent"))
    state=quick_state(p)
    if key not in NAMES or state=="booting":return state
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

class Processes:
    """One background scan per client. Only a later snapshot can use its results."""
    def __init__(self):
        self.worker=None
        self.cache={}
    def update(self,rows):
        fresh={}
        batch=[]
        busy=self.worker and self.worker.is_alive()
        for p in rows:
            if p["kind"] not in NAMES or p.get("launch_pending") or not p.get("terminal_id"):continue
            session=p.get("agent_session")
            if isinstance(session,dict):session=session.get("kind"),session.get("value")
            key=(p["pane_id"],p["terminal_id"],p["kind"],p.get("agent_name"),session,
                 p["state"],p.get("state_change_seq"))
            # A new slot after a state change cannot inherit a late result, even on A -> B -> A.
            slot=fresh[key]=self.cache.get(key,[])
            if slot:p["state"]=slot[0]
            elif not busy and len(batch)<64:batch.append((key,slot,p.copy()))
        self.cache=fresh
        if not batch:return
        def scan():
            for key,slot,pane in batch:
                if self.cache.get(key) is slot:slot.append(task_state(pane))
        self.worker=threading.Thread(target=scan,daemon=True)
        self.worker.start()

def collect(s,processes=None):
    groups={w["workspace_id"]:w["label"] for w in s["workspaces"]}
    tabs={t["tab_id"]:t["label"] for t in s["tabs"]}
    agents={a["pane_id"]:a for a in s.get("agents",[])}
    out=[]
    for p in s["panes"]:
        pid=p["pane_id"]
        if home(p) or live(p,agents.get(pid)) or pid==PANE:continue
        agent=agents.get(pid,{})
        if agent.get("terminal_id",p.get("terminal_id"))==p.get("terminal_id"):
            p["agent"]=p.get("agent") or agent.get("agent")
            p["agent_name"]=agent.get("name",p.get("agent_name"))
            p["agent_session"]=agent.get("agent_session") or p.get("agent_session")
            p["agent_status"]=agent.get("agent_status",p.get("agent_status","unknown"))
            p["state_change_seq"]=agent.get("state_change_seq",p.get("state_change_seq"))
            p["launch_pending"]=agent.get("launch_pending",p.get("launch_pending"))
        key=norm(p.get("agent"))
        p["state"]=quick_state(p)
        p["kind"]=key
        tab=clean(tabs.get(p["tab_id"],""))
        title=clean(p.get("label") or "")
        if not title and tab and not tab.isdigit() and tab not in NAMES.values():title=tab
        p["desk_title"]=title or NAMES.get(key,key or "终端")
        p["folder"]=display_dir(project(p))
        p["space"]=clean(groups.get(p["workspace_id"],""))
        p["tab_label"]=tab
        out.append(p)
    if processes:processes.update(out)
    return sorted(out,key=lambda p:RANK.index(p["state"]))

def report(s,items,cache,ref=None):
    now=time.monotonic()
    seen=set()
    def put(kind,ident,**params):
        key=(kind,ident)
        seen.add(key)
        if key in cache and cache[key][0]==params and now-cache[key][1]<50:return
        try:
            api(kind+".report_metadata",**{kind+"_id":ident},source=APP,ttl_ms=75000,**params)
            cache[key]=(params,now)
        except (OSError,DeskError,ValueError):pass
    if PANE:
        put("pane",PANE,tokens={"hd_home":"1","hd_version":"2","hd_ref":ref})
    for p in items:
        key=p["kind"]
        if not key:continue
        st=p["state"]
        name=NAMES.get(key,key.title())
        labels={k:LABELS[k] for k in ("idle","working","done","blocked","unknown")}
        if st in ("stopped","background","booting"):labels={k:LABELS[st] for k in labels}
        if st in ("done","idle"):
            labels["done"]=labels["idle"]=LABELS[st]
        folder=p["folder"]
        if p["desk_title"]!=name:folder=p["desk_title"]
        note={"stopped":"输入 fg 恢复","blocked":"点击查看请求","done":"点击查看结果"}.get(st)
        put("pane",p["pane_id"],agent=p["agent"],state_labels=labels,display_agent=name,
            tokens={"hd_kind":name,"hd_tip":note,"hd_folder":folder[:36],"hd_state":st})
    for w in s["workspaces"]:
        wid=w["workspace_id"]
        group=[p for p in items if p["workspace_id"]==wid]
        count=lambda *ks:sum(p["state"] in ks for p in group)
        bad=count("blocked","stopped")
        stats=f'{len(group)-count("shell")} 助手  {count("shell")} 终端'
        alert="  ".join(f'{count(k)} {LABELS[k]}' for k in ("blocked","stopped") if count(k)) or None
        info="  ".join(f'{count(k)} {LABELS[k]}' for k in ("working","done") if count(k)) or None
        put("workspace",wid,tokens={"hd_info":stats,"hd_alert":alert,"hd_run":info if not bad else None,
             "hd_home_hint":"⌃B  ↵  首页" if w.get("focused") else None})
    for key in list(cache):
        if key not in seen:cache.pop(key,None)
