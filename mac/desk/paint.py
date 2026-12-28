"""Terminal compositor. The art and all widgets live on Herdr's real cell grid."""
from functools import lru_cache
import math
import sys
import unicodedata as ud

BG="1e1e2e"; CARD="27293d"; SEL="303852"; INK="e4e8f8"; DIM="a8b1cd"; QUIET="8f9aba"; FAINT="515a79"
RULE="373c55"; MINT="82e5c9"; PEACH="ffb493"; LILAC="c9b4ff"; BLUE="98c6ff"; GOLD="ffd78e"; ROSE="ffa4b7"
TONES={"codex":MINT,"claude":PEACH,"agy":LILAC,"":BLUE}
TINT={"codex":"203b3e","claude":"402f37","agy":"352f50","":"273752"}
HUES=dict(stopped=GOLD,blocked=PEACH,working=BLUE,done=MINT,idle=DIM,background=LILAC,unknown=DIM,shell=DIM,booting=BLUE)
MARKS=dict(stopped="Ⅱ",blocked="!",working="●",done="✓",idle="○",background="◇",unknown="·",shell="›",booting="◌")
ESC="\033["
@lru_cache(2048)
def cw(c):
    if ud.combining(c) or c in "\ufe0e\ufe0f":return 0
    return 2 if ud.east_asian_width(c) in ("W","F") else 1
def width(s):return sum(map(cw,s))
def fit(s,n,middle=False):
    if n<1:return ""
    if width(s)<=n:return s
    tail=""
    if middle and n>=9:
        left=(n-1)//2
        end=n-1-left
        for c in reversed(s):
            if end<cw(c):break
            tail=c+tail;end-=cw(c)
    avail=n-1-width(tail)
    head=""
    for c in s:
        if avail<cw(c):break
        head+=c;avail-=cw(c)
    return head+"…"+tail
@lru_cache(4096)
def rgb(c):return ";".join(str(int(c[i:i+2],16)) for i in (0,2,4))
@lru_cache(4096)
def style(fg,bg,bold=False):
    return f"{ESC}0;{'1;' if bold else ''}38;2;{rgb(fg)};48;2;{rgb(bg)}m"
def mix(a,b,t):
    t=min(1,max(0,t))
    return "".join(f"{round(int(a[i:i+2],16)*(1-t)+int(b[i:i+2],16)*t):02x}" for i in (0,2,4))
def smooth(t):
    t=max(0,min(1,t));return t*t*(3-2*t)
def curve(knots,x):
    for (x0,y0),(x1,y1) in zip(knots,knots[1:]):
        if x<x1:return y0+(y1-y0)*(x-x0)/(x1-x0)
    return knots[-1][1]
def rand(x,y):
    n=(x*374761393+y*668265263)&0xffffffff
    n=((n^(n>>13))*1274126177)&0xffffffff
    return ((n^(n>>16))&65535)/65535

# A hand-plotted panorama with a half-cell vertical pitch. No images, network or animation.
LETTERS={
    "H":["10001","10001","10001","11111","10001","10001","10001"],
    "E":["11111","10000","10000","11110","10000","10000","11111"],
    "R":["11110","10001","10001","11110","10100","10010","10001"],
    "D":["11110","10001","10001","10001","10001","10001","11110"],
}
@lru_cache(16)
def panorama(w,h,phase):
    """Pixel sunset. Each pair of rows is packed into foreground/background half blocks."""
    rows=h*2
    large=w>=91 and h>=7
    small_letters={
        "H":["1001","1001","1111","1001","1001"],
        "E":["1111","1000","1110","1000","1111"],
        "R":["1110","1001","1110","1010","1001"],
        "D":["1110","1001","1001","1001","1110"]}
    letters=LETTERS if large else small_letters
    stride=6 if large else 5
    textx=3 if large else 2
    start=min(w-12,textx+stride*5)
    fade_end=max(start+8,round(w*.49))
    stretch=w-start
    sx=start+int(stretch*.69)
    sy=round(rows*.41)
    radius=max(1.65,h*.36)
    horizon=round(rows*.695)
    width_adj=.84
    grid=[["252942"]*rows for _ in range(w)]
    def px(x,y,hue):
        if 0<=x<w and 0<=y<rows:grid[x][y]=hue
    for x in range(start,w):
        for y in range(rows):
            t=y/rows
            col=mix("292755","92579a",t/.395) if t<.395 else mix("92579a","ff9c78",(t-.395)/.24)
            if rand(x+38,y+16)>.958 and t<.39:col=mix(col,"fff4ed",.48+rand(x,y)*.37)
            r=math.hypot((x-sx)*width_adj,y-sy)
            col=mix(col,"ffbe86",.36*max(0,1-r/(radius*2.1))**1.18)
            if r<=radius+.08:col=mix("fff1bc","ffb980",.35+(y-sy)*.58/radius)
            grid[x][y]=col
    for t,ry in ((.41,.18),(.81,.11),(.24,.24),(.97,.14)):
        x=start+int(t*stretch);y=int(rows*ry)
        if abs(x-sx)>radius+3:
            px(x,y,"fff6e6")
            if w>=95:
                for dx,dy in ((-1,0),(1,0),(0,-1),(0,1)):px(x+dx,y+dy,mix(grid[x][y],"4d427d",.68))
    for x in range(start,w):
        u=(x-start)/stretch
        # Receding ridges with highlights on the sides facing the sun.
        for j,(knots,tone,lit) in enumerate((
          ([(0,.6),(.12,.32),(.25,.51),(.33,.35),(.39,.57),(.455,.28),(.54,.52),(.56,.44),(.66,.668),(.7,.70),(.78,.52),(.85,.21),(.9,.46),(.95,.35),(1,.53)],"985586","ed9b9d"),
          ([(0,.47),(.17,.54),(.29,.43),(.4,.63),(.456,.47),(.532,.635),(.59,.56),(.64,.7),(.72,.69),(.78,.58),(.86,.465),(.94,.61),(1,.40)],"63477e","aa6c9e"))):
            v=curve(knots,u)
            delta=curve(knots,min(u+.008,1))-v
            top=round((v+.055*(rand(x,j)-.5))*rows)
            for y in range(top,rows):px(x,y,tone)
            if (delta>0)==(x<sx) and top<round(rows*.6):px(x,top,lit)
        for y in range(horizon,rows):
            depth=(y-horizon)/max(1,rows-horizon)
            val=mix("a76595","343264",depth)
            if abs(x-sx)<(1.15-depth*.8)*radius+1 and rand(x,y)>.14:
                val=mix("ffdf9b","e89593",depth)
            elif rand(x,y)>.76:val=mix(val,"ffc59a",.38)
            px(x,y,val)
    def pine(x,base,ht,col):
        for dy in range(ht):
            py=base-ht+dy
            spread=int(dy*.26+(dy%3)*.22)
            if dy==ht-1:spread=0
            for i in range(-spread,spread+1):px(x+i,py,col)
    for j,(ridge,tone) in enumerate((
       ([(0,.46),(.19,.53),(.3,.7),(.46,.66),(.60,.80),(.69,.87),(.76,.8),(.82,.67),(.89,.70),(1,.44)],"413769"),
       ([(0,.42),(.1,.56),(.27,.64),(.42,.87),(.54,.91),(.69,1.09),(.78,.96),(.925,.77),(1,.73)],"26264b"))):
        for x in range(start,w):
            u=(x-start)/stretch
            top=round((curve(ridge,u)+(rand(x,27+j)-.5)*.045)*rows)
            if abs(x-sx)<radius*(1.45 if j==0 else 1.9):continue
            for y in range(top,rows):px(x,y,tone)
            if rand(x,104+j)>.70 and abs(u-.69)>.126:
                pine(x,top+1,int(1+rand(x+1,82+j)*rows*(.17 if j==0 else .26)),tone)
    for u,scale in ((.06,.51),(.15,.45),(.235,.37),(.315,.48),(.385,.285),(.90,.29),(.965,.53),(.995,.38)):
        pine(start+round((stretch-1)*u),rows,round(rows*scale),"1f2244")
    for x in range(start,min(w,fade_end)):
        t=smooth((x-start+.5)/max(1,fade_end-start))
        for y in range(rows):grid[x][y]=mix("252942",grid[x][y],t)
    logo_top=max(1,(rows-len(letters["H"])-3)//2)
    for ix,ch in enumerate("HERDR"):
        for y,bits in enumerate(letters[ch]):
            for x,bit in enumerate(bits):
                if bit=="1":px(textx+ix*stride+x,logo_top+y,mix("f1efff","c8d2ff",y/7))
    return [[(grid[x][y*2],grid[x][y*2+1]) for x in range(w)] for y in range(h)]

class Canvas:
    def __init__(self,w,h):
        self.w=w;self.h=h
        self.lines=[[] for _ in range(h)]
        self.hits=[]
        self.numbers=[]
        self.nav=None
    def number(self,pid):
        self.numbers.append(pid)
        return str(len(self.numbers)) if len(self.numbers)<=9 else "·"
    def put(self,x,y,s,fg=INK,bg=BG,bold=False,n=None,middle=False):
        if not (0<=y<self.h and 0<=x<self.w):return
        text=fit(s,min(self.w-x,n if n is not None else self.w),middle)
        if text:self.lines[y].append(f"{ESC}{y+1};{x+1}H"+style(fg,bg,bold)+text)
    def bar(self,x,y,w,h,bg,act=None):
        for dy in range(h):self.put(x,y+dy," "*w,INK,bg)
        if act:self.hit(x,y,w,h,act)
    def hit(self,x,y,w,h,act):self.hits.append((x,y,w,h,act))
    def button(self,x,y,text,act,fg=INK,bg=CARD):
        self.put(x,y,text,fg,bg,True)
        self.hit(x,y,width(text),1,act)
    def click(self,x,y):
        return next((action for l,t,w,h,action in reversed(self.hits) if l<=x<l+w and t<=y<t+h),None)
    def scene(self,x,y,w,h,phase):
        for dy,row in enumerate(panorama(w,h,phase)):
            old=None
            runs=[f"{ESC}{y+dy+1};{x+1}H"]
            for color in row:
                if color!=old:runs.append(style(*color));old=color
                runs.append("▀" if color[0]!=color[1] else " ")
            self.lines[y+dy].append("".join(runs))
    def paint(self,old):
        same=old and (old.w,old.h)==(self.w,self.h)
        spans=[] if same else [ESC+"0m"+ESC+"2J"]
        for y,line in enumerate(self.lines):
            if same and old.lines[y]==line:continue
            spans+=[f"{ESC}{y+1};1H{ESC}0m{ESC}2K",*line]
        if spans:
            sys.stdout.write(ESC+"?2026h"+"".join(spans)+ESC+"0m"+ESC+"?2026l")
            sys.stdout.flush()
