from pathlib import Path
import os,sys,json,re,time
from sys import path
lab=Path(os.environ['HD_TOUCH_LAB'])
path.insert(0,str(lab/'desk'))
import runtime as rt
assert '/work/lab.' in rt.SOCK
s=rt.snapshot();p=s['panes'][0]
print('pane selection',p['pane_id'],[k for k in p if 'scroll' in k or 'mode' in k or 'screen' in k])
for src in ['recent','recent-unwrapped','recent_unwrapped','visible']:
 try:
  x=rt.api("pane.read",pane_id=p['pane_id'],source=src,lines=200,format='ansi')['read']
  print(src,x['format'],len(x['text'].splitlines()),repr(x['text'][:76]),repr(x['text'][-90:]))
 except Exception as e:print(src,str(e)[:55])
print('pane scroll metrics',p.get('scroll'))
