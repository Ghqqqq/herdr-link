"""Passive history for the one terminal explicitly attached by the phone.
No key synthesis, alternate-screen probes, disk transcript or background service.
"""
from __future__ import annotations
import concurrent.futures, re, json, time
from runtime import api,snapshot,home

CONTROL=re.compile(r'\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[ -/]*[@-~])|[\x00-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f]')
LINK=re.compile(r"""(?<![\w./@-])(?:https?://)?(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):[0-9]{2,5}(?![0-9a-zA-Z_@])(?:[/?#][^\s\x00-\x1f<>"'`，。！？、；（）【】《》]{0,1500})?""",re.I)
MAX_LINES=2400
MAX_BYTES=262144
def text_lines(data):
    return [CONTROL.sub("",v).expandtabs(4).rstrip()[:800] for v in data.replace("\r\n","\n").replace("\r","\n").split("\n")]
def links(text):
    out=[]
    for m in LINK.finditer(text):
        s=m.group(0).rstrip('.,;:!?)]}>')
        if '://' not in s:s='http://'+s
        if s in out:out.remove(s)
        out.append(s)
        if len(out)>12:del out[0]
    return out[::-1]
def capped(rows,limit):
    block=[];used=0
    for line in reversed(rows[-limit:]):
        size=len(line.encode('utf-8'))+3
        if used+size>MAX_BYTES:break
        used+=size;block.append(line)
    return block[::-1]
def read_snapshot(pid,tid,limit,height):
    p=next((p for p in snapshot()['panes'] if p.get('terminal_id')==tid and p['pane_id']==pid and not home(p)),None)
    if not p:return None
    meta=p.get('scroll') or {}
    viewport=min(360,max(1,int(meta.get('viewport_rows') or height)))
    def read(src,n):
        # The explicit ANSI mode is passive, including for full-screen agents.
        return api("pane.read",pane_id=pid,source=src,lines=n,format="ansi")["read"]
    full=read("recent",min(3000,limit+viewport+2))
    seen=read("visible",viewport)
    if full.get('format')!='ansi' or seen.get('format')!='ansi':return None
    rows=text_lines(full.get("text",""))
    visible=text_lines(seen.get("text",""))
    if not rows or not visible:return None
    size=len(visible)
    if size<=len(rows) and rows[-size:]==visible:
        past=rows[:-size]
    else:
        # During output the visible window can advance between the two reads.
        # Keep the last stable snapshot if the alignment isn't reliable.
        if full.get('revision')!=seen.get('revision'):return None
        past=rows[:-viewport]
    safe=capped(past,limit)
    more=len(safe)<len(past) or bool(full.get("truncated")) or int(meta.get("max_offset_from_bottom") or 0)>len(safe)
    more=bool(more and limit<MAX_LINES and len(safe)>=limit)
    # Look only in this terminal and only for loopback URLs. Unwrap long links.
    scan=read("recent_unwrapped",min(260,limit+viewport))
    raw=scan.get("text","") if scan.get("format")=='ansi' else ""
    candidates=links(CONTROL.sub("",raw[-98304:]))
    return safe,more,candidates

def delta(previous,rows):
    if not rows or not previous:return False,rows
    if rows==previous:return True,[]
    # A shifted bounded window usually overlaps, even when its total length
    # stays fixed. Anchor on a multi-line tail to avoid a repeated blank.
    count=min(6,len(previous))
    pattern=previous[-count:]
    if not any(x.strip() for x in pattern):return False,rows
    for end in range(len(rows),max(0,len(rows)-200),-1):
        if end<count:break
        if rows[end-count:end]!=pattern:continue
        overlap=min(end,len(previous))
        if rows[:end]==previous[-overlap:] and end==overlap:
            return True,rows[end:]
    return False,rows
class Reader:
    def __init__(self,send):
        self.send=send
        self.pool=concurrent.futures.ThreadPoolExecutor(max_workers=1,thread_name_prefix='history')
        self.future=None
        self.clear()
    def clear(self):
        self.tag=object()
        self.limit=0;self.due=0;self.latest=-1;self.rows=[];self.more=None;self.urls=[]
        self.reset=True;self.seed=[]
    def request(self,n):
        self.limit=max(60,min(MAX_LINES,n));self.latest=-1;self.due=0;self.reset=True
    def tick(self,ch,now):
        if self.future and self.future.done():
            f=self.future;self.future=None
            if ch and self.tag is self.started and self.requested==self.limit and self.geometry==(ch.width,ch.height):
                try:value=f.result()
                except Exception:value=None
                if value is None:
                    self.latest=-1; self.due=now+1.2
                else:
                    rows,more,urls=value
                    if self.seed:
                        first=list(wrap_source(self.seed,max(24,ch.width)))
                        joined=first+rows
                        rows=capped(joined,self.limit)
                        more=more or (len(rows)<len(joined) and len(rows)>=self.limit and self.limit<MAX_LINES)
                        urls=list(dict.fromkeys(urls+links("\n".join(self.seed))))[:12]
                    append,chunk=delta(self.rows,rows) if not self.reset else (False,rows)
                    if self.reset or chunk or not append or self.more!=more or urls!=self.urls:
                        self.send(dict(type="history",id=ch.tid,history=chunk,appendRows=append,
                                       historyMore=more,historyCount=len(rows),limit=self.limit,urls=urls))
                    self.rows=rows;self.more=more;self.urls=urls;self.reset=False
        if not ch or not ch.ready or ch.pending_size or not self.limit or self.future:return
        if now<self.due or self.latest==ch.generation:return
        self.latest=ch.generation;self.due=now+1.35;self.started=self.tag;self.requested=self.limit
        self.geometry=(ch.width,ch.height)
        self.future=self.pool.submit(read_snapshot,ch.pane['pane_id'],ch.tid,self.limit,ch.height)
    def stop(self):
        self.pool.shutdown(wait=False,cancel_futures=True)

def is_alt_candidate(p):
    return (p.get("agent") in ("claude","claude-code","codex","agy","antigravity","antigravity-cli")
            and (p.get("scroll") or {}).get("max_offset_from_bottom")==0
            and (p.get("scroll") or {}).get("offset_from_bottom")==0)

def preload_idle(p):
    """Herdr may collect overlapping pages on a wheel-aware, idle alternate
    screen before control opens. This happens only on a user-selected attach;
    Herdr restores the end and the actual controller ID is checked again."""
    if not is_alt_candidate(p) or p.get('agent_status') not in ('idle','done') or p.get('launch_pending'):
        return []
    try:
        pid=p['pane_id'];height=p['scroll']['viewport_rows']
        if type(height) is not int or not (6<=height<=240):return []
        snap=api("pane.read",pane_id=pid,source="recent",format="text",lines=height+128)["read"]
        if snap.get("pane_id")!=pid:return []
        text=text_lines(snap.get("text","").removesuffix("\n"))
        if len(text)<=height:return []
        return capped(text[:-height],128)
    except Exception:return []

def wrap_source(rows,columns):
    import unicodedata
    for row in rows:
        prior=0;n=0
        for index,ch in enumerate(row):
            w=0 if unicodedata.combining(ch) else (2 if unicodedata.east_asian_width(ch) in ("W","F") else 1)
            if n+w>columns:
                yield row[prior:index];prior=index;n=0
            n+=w
        yield row[prior:]
