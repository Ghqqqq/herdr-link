"""Pictures of the home. shots.py <folder> [name …]

Runs the desk on invented data, sends its real output through a small terminal
model and lets Chrome draw the cells over the wallpaper that is chosen, at its strength.
"""
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import fakes
import look
from fakes import World, busy, later, pile, quiet, session, approve

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CW, CH = 8.5, 21

PAGE = """<!doctype html><meta charset=utf-8><style>body{margin:0;background:#1b1c30}canvas{display:block}</style>
<canvas id=c></canvas><script>
const S=%s,W=%s,H=%s,P=18,Q=12;const cv=document.getElementById('c'),r=2;
const w=S.w*W+2*P,h=S.h*H+2*Q;cv.width=w*r;cv.height=h*r;cv.style.width=w+'px';cv.style.height=h+'px';
const c=cv.getContext('2d');c.scale(r,r);const img=new Image();
const font=(b)=>(b?'700 ':'400 ')+'14px "Maple Mono NF CN"';
Promise.all([img.decode?(img.src='data:image/png;base64,%s',img.decode()):0,document.fonts.ready]).then(()=>{
 c.fillStyle='#1b1c30';c.fillRect(0,0,w,h);const k=Math.max(w/img.width,h/img.height);c.globalAlpha=%s;
 c.drawImage(img,(w-img.width*k)/2,h-img.height*k,img.width*k,img.height*k);c.globalAlpha=1;
 S.cells.forEach((row,y)=>row.forEach((q,x)=>{if(q[2]){c.fillStyle='#'+q[2];c.fillRect(P+x*W,Q+y*H,W+.3,H+.3)}}));
 S.cells.forEach((row,y)=>row.forEach((q,x)=>{const X=P+x*W,Y=Q+y*H;if(!q[0]||(q[0]==' '&&!q[3]))return;c.fillStyle='#'+(q[1]||'f1f1f7');
  if(q[0]=='▀')return c.fillRect(X,Y,W+.3,H/2);if(q[0]=='▄')return c.fillRect(X,Y+H/2,W+.3,H/2+.3);
  if(q[0]=='━')return c.fillRect(X,Y+H/2-1,W+.3,2);
  c.font=font(q[3]&1);c.fillText(q[0],X,Y+H/2+5);if(q[3]&2)c.fillRect(X,Y+H-3,W*(row[x+1]&&row[x+1][0]===''?2:1),1)}));
 if(S.cursor){c.fillStyle='#f1f1f7';c.fillRect(P+S.cursor[0]*W,Q+S.cursor[1]*H+2,2,H-4)}
 document.title='ready'});
</script>"""


def shoot(world, path):
    s = world.screen
    data = json.dumps(dict(w=s.w, h=s.h, cells=s.cells, cursor=[s.x, s.y] if s.cursor else None), ensure_ascii=False)
    page = Path(tempfile.mkdtemp(prefix="desk-"))/"page.html"
    now = world.desk.settings
    paper = look.DRAWN/look.PAPERS.get(now["wallpaper"], look.PAPERS["night"])[1]
    page.write_text(PAGE % (data, CW, CH, base64.b64encode(paper.read_bytes()).decode(),
                            0 if now["wallpaper"] == "plain" else look.opacity(now)))
    size = f"{round(s.w*CW+36)},{round(s.h*CH+24)}"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
                    f"--window-size={size}", "--virtual-time-budget=2500", f"--screenshot={path}", page.as_uri()],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


def offline(w, h):
    world = World(w=w, h=h)
    world.client.online, world.client.sessions, world.client.changed = False, [], True
    return world.turn().turn()


def without(w, h):
    return World(w=w, h=h, client=False).settle(4)


def one(w, h, **more):
    rows = [r for r in busy() if r["id"] != "term_seg"]
    rows[0].update(more)
    return World(rows, w, h)


def changed(w, h):
    world = one(w, h).key("y")
    world.sessions[0]["prompt"] = approve("git push --force origin release/2.4", tag="new")
    world.client.changed = True
    return world.finish("rejected", "请求已变化，请查看最新内容。")


def unresolved(w, h):
    """The answer may have arrived, nobody knows, and meanwhile the session works again."""
    world = one(w, h).key("y")
    del world.sessions[0]["prompt"]
    world.sessions[0]["state"] = "working"
    world.client.changed = True
    return world.finish("unknown", "操作结果未确认，请查看会话。")


def crew(w, h):
    return World(w=w, h=h).key("down", "down").settle()


LONG = " && ".join(f"kubectl --context production rollout restart deployment/service-{i} --namespace shop" for i in range(44))


def page_of(*keys):
    return lambda w, h: World(quiet(), w, h).key(*keys)


def folders(w, h):
    root = Path(tempfile.mkdtemp(prefix="desk-"))/"Projects"
    for name in ("afterglow", "atlas", "harbor", "lumen", "notes", "paper-draft", "tidebook", "周报"):
        (root/name).mkdir(parents=True)
    world = World(quiet(), w, h)
    world.desk.folders(root)
    return world.settle()


def phone(w, h):
    """The narrow layout, as Termius shows it."""
    return World(w=w, h=h, phone=dict(fakes.PHONE, version="1.2", cols=w, rows=h))


def chosen(make, *keys, **more):
    """A scene with these settings. They hold only for it."""
    def scene(w, h):
        fakes.fresh()
        look.put(more)
        return make(w, h).key(*keys)
    return scene


HOME = lambda w, h: World(w=w, h=h)
CALM = lambda w, h: World(quiet(), w, h)
NEW = {"claude.model": "opus", "claude.effort": "xhigh", "codex.access": "ask"}

SCENES = {
    "busy": lambda w, h: World(w=w, h=h), "idle": lambda w, h: World(quiet(), w, h), "offline": offline, "nobridge": without,
    "one": one, "five": lambda w, h: World(pile(), w, h), "five-long": lambda w, h: World(pile(), w, h).key("down", "down"),
    "plan": lambda w, h: World(pile(), w, h).key("down", "down", "down", "down"),
    "too-long": lambda w, h: one(w, h, prompt=approve(LONG, tag="long")), "unresolved": unresolved,
    "sending": lambda w, h: one(w, h).key("y"), "changed": changed, "armed": lambda w, h: one(w, h).key("right", "y"),
    "warning": lambda w, h: one(w, h, prompt=approve('echo "$(date +%s)" > stamp.txt', tag="w") | dict(
        note="Write the time to stamp.txt", warning="Quoted text in this command can't be checked before it runs")),
    "crew": crew, "board": lambda w, h: World(w=w, h=h).key("v").settle(3),
    "choice": lambda w, h: World(w=w, h=h).key("down"), "search": lambda w, h: World(w=w, h=h).key("/", "分", "词"),
    "rename": lambda w, h: World(quiet(), w, h).key("r", "新"),
    "accounts": page_of("u"), "accounts-confirm": page_of("u", "down", "enter"), "remote": page_of("m"),
    "remote-confirm": page_of("m", "enter"), "iphone": page_of("i"), "help": page_of("?"),
    "folders": folders, "phone": phone, "empty": lambda w, h: World([], w, h),
    **{f"{paper}-{much}{end}": chosen(make, wallpaper=paper, strength=much) for paper in look.PAPERS for much in look.STRENGTHS
       for end, make in (("", HOME), ("-calm", CALM))},
    "plain": chosen(HOME, wallpaper="plain"), "nosky": chosen(CALM, sky="off"),
    "settings": chosen(CALM, ","), "settings-dusk": chosen(CALM, ",", "down", wallpaper="dusk", **NEW),
    "settings-new": chosen(CALM, ",", *["down"]*5, wallpaper="dawn", **NEW),
    "settings-phone": chosen(phone, ",", "down"),
}
SIZES = [(160, 44), (132, 40), (100, 30), (80, 24), (60, 20)]
PHONES = [(46, 26), (92, 20)]

if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    wanted = sys.argv[2:]
    for name, make in SCENES.items():
        for w, h in PHONES if name.endswith("phone") else SIZES[:3:2] if name.startswith(tuple(look.PAPERS)) else SIZES:
            full = f"{name}-{w}x{h}"
            if wanted and not any(v in (name, full, f"{w}x{h}") for v in wanted):
                continue
            world = make(w, h)
            assert world.screen.cells == world.desk.last.cells and not world.desk.faults, "the painted screen differs from the page"
            shoot(world, out/(full+".png"))
            print(full, flush=True)
