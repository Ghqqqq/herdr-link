"""Switch only data sources in the temporary test process. Production code never contains test accounts."""
from pathlib import Path
import os,sys,json,shutil,uuid,datetime
source=Path(__file__).resolve().parents[1]/'desk'
temp=Path(os.environ['XDG_CONFIG_HOME'])
assert temp.resolve().parent==Path.cwd()/'work' and temp.name.startswith('lab.')
desk=temp/'desk'
desk.mkdir()
for item in list(source.glob('*.py'))+[source/'.zshenv']:
    shutil.copy2(item,desk/item.name)
cache=temp/'switcher'
cache.mkdir()
def dt(hrs):
    return (datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(hours=hrs)).isoformat()
profiles=[];entries=[]
for i,(p,label,w,h) in enumerate([("codex","Research",72,None),("codex","Studio",37,None),("antigravity","Personal",66,42),("antigravity","Team",92,None)]):
    key=str(uuid.UUID(f"{i+17:04x}0aaa-4140-4bdb-9d45-16baf84a05af"))
    profiles.append(dict(id=key,provider=p,displayName=label,email=f'example{i}@example.invalid'))
    usage=dict(remainingPercent=w,resetsAt=dt(81))
    if h is not None:usage.update(fiveHourRemainingPercent=h,fiveHourResetsAt=dt(2.3))
    if p=="antigravity":usage.update(primaryGroupName="Gemini",secondaryGroups=[dict(name="Other",remainingPercent=54,resetsAt=dt(21))])
    entries.append(dict(profileID=key,usage=usage,fetchedAt=dt(-.02)))
(cache/'accounts.json').write_text(json.dumps(dict(accounts=profiles,activeAccountID=profiles[0]['id'],activeAntigravityAccountID=profiles[2]['id'])))
(cache/'subscription-cache.json').write_text(json.dumps([{'profileID':profiles[i]['id'],'value':dict(planType=plan,isActive=True,fetchedAt=dt(-.02),activeUntil=dt(250))} for i,plan in enumerate(['promax','pro'])]))
(cache/'usage-cache.json').write_text(json.dumps(dict(entries=entries)))
(temp/'aliases').write_text('Host compute-lab render-lab\nHost staging\nHost *\n  ServerAliveInterval 60\n')
p=desk/'accounts.py';s=p.read_text().replace('SUPPORT=BASE/"Library/Application Support/Codex Account Switcher"','SUPPORT=Path(os.environ["XDG_CONFIG_HOME"])/"switcher"');p.write_text(s)
p=desk/'remote.py';s=p.read_text().replace('BASE/".ssh/config"','Path(os.environ["XDG_CONFIG_HOME"])/"aliases"');p.write_text(s)
# All remote tests replace external executables with a local argv recorder.
# "machine list" remains a local empty list, without SSH probing.
test_switch=desk/'AccountBridge'
test_switch.write_text('#!/usr/bin/python3\nimport sys,json\nx=json.load(sys.stdin)\nassert x["provider"]=="antigravity"\nsys.exit(10)\n')
test_switch.chmod(0o700)
h=desk/'safe-endpoint' 
h.write_text("""#!/bin/zsh
printf '%s\\n' "$@" > "$XDG_CONFIG_HOME/endpoint-argv"
print "TEST ONLY: no network"
""")
h.chmod(0o700)
f=desk/'remote.py'
s=f.read_text()
s=s.replace('    if action in ("codex","claude","agy"):', '    args=[str(ROOT/"safe-endpoint"),*args]\n    if action in ("codex","claude","agy"):')
f.write_text(s)

# Inject only a synthetic terminal size and a connected flag for fold-layout test cases.
if os.environ.get("HD_TEST_FOLD"):
    p=desk/"desk.py"
    txt=p.read_text().replace("self.connection=link_status()", "self.connection=link_status() if not (Path(os.environ['XDG_CONFIG_HOME'])/'geometry.json').exists() else __import__('json').loads((Path(os.environ['XDG_CONFIG_HOME'])/'geometry.json').read_text())")
    p.write_text(txt)
