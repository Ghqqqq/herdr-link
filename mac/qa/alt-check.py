from pathlib import Path
import os,sys,time,re,json,select,base64
lab=Path(os.environ['HD_TOUCH_LAB']);sys.path.insert(0,str(lab/'desk'))
import runtime as rt
from stream import Channel
assert "/work/lab." in rt.SOCK and "data %04d" in (lab/"echo-only").read_text()
p=rt.snapshot()['panes'][-1]
rt.api("pane.report_agent",pane_id=p['pane_id'],source='qa.local',agent='claude',state='idle',seq=15)
def report(what):
 p=rt.snapshot()['panes'][-1]
 print(what,'scroll metrics',p.get('scroll'),'agent',p.get("agent_status"))
 for fmt,src in [('ansi','recent'),('text','recent'),('text','visible')]:
  t=time.monotonic()
  try:
   r=rt.api('pane.read',pane_id=p['pane_id'],source=src,format=fmt,lines=200)['read']
   print(src,fmt,'lines',len(r["text"].splitlines()),'top',repr(r['text'][:16]),'sec',round(time.monotonic()-t,2))
  except Exception as e:print('read failed',repr(e))
from reading import preload_idle,is_alt_candidate
pane=rt.snapshot()['panes'][-1]
assert is_alt_candidate(pane)
assert preload_idle({**pane,'agent_status':'working'})==[]
assert preload_idle({**pane,'agent_status':'blocked'})==[]
timer=time.monotonic();seed=preload_idle(pane)
print("prefetch",len(seed),round(time.monotonic()-timer,3))
assert len(seed)>=100 and "0460" in rt.api("pane.read",pane_id=pane["pane_id"],source="visible",format="ansi")["read"]["text"][:16]
ch=Channel(p,50,22)
time.sleep(.5)
report("controller")
ch.enqueue('scroll',direction='up',lines=12)
time.sleep(.4)
report("scrolled")
try:
 b=os.read(ch.fd,65536).splitlines()
 for frame in [json.loads(x) for x in b if x.startswith(b'{')]:
  if "bytes" not in frame:continue
  fields=base64.b64decode(frame['bytes'])
  print('frame',frame.get('full'),re.findall(rb'data \d+',fields)[:1],len(fields))
except Exception as e: print(type(e).__name__)
ch.close()
