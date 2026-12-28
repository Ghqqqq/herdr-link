import os,sys,time
from pathlib import Path
lab=Path(os.environ['HD_TOUCH_LAB'])
assert str(lab)==os.environ['HOME'] and '/work/lab.' in str(lab)
sys.path.insert(0,str(lab/'desk'))
import runtime as r
d=lab/'desk'
# Simulated launches in this lab create only a non-executable echo session.
p=d/'runtime.py';s=p.read_text()
s=s.replace('        if not kind:return pid','        return pid')
p.write_text(s)
assert 'work/lab.' in r.SOCK and r.SOCK==str(lab/'herdr/herdr.sock')
directory=str(lab/'Projects/Orbit')
pid=r.api('workspace.create',label='Orbit',cwd=directory,focus=True)['root_pane']['pane_id']
r.api('pane.rename',pane_id=pid,label='项目终端')
for kind,label,title,state in [('codex','Codex','更新首页布局','working'),('agy','Antigravity','检查图标资源','done'),('claude','Claude Code','确认测试结果','blocked')]:
 p=r.api("tab.create",cwd=directory,label=label,focus=False)['root_pane']['pane_id']
 r.api("pane.rename",pane_id=p,label=title)
 r.api("pane.report_agent",pane_id=p,source="qa.local",agent=kind,state='working' if state=='done' else state,seq=1)
 if state=="done":
  time.sleep(.35);r.api("pane.report_agent",pane_id=p,source="qa.local",agent=kind,state='idle',seq=2)
time.sleep(.6)
for p in r.snapshot()['panes']:
 info=r.api('pane.process_info',pane_id=p['pane_id'])['process_info']
 assert all('echo-only' in (proc.get('cmdline') or '') for proc in info['foreground_processes']) and len(info['foreground_processes'])==1,"A real shell cannot be used for the UI lab"
print('Four isolated echo programs, no executable shell.')
