"""The local Herdr command protocol for a single explicitly chosen terminal."""
from __future__ import annotations
import base64,errno,json,os,re,subprocess,time

from paint import ESC,INK,MINT,LILAC,BLUE,CARD,PEACH,DIM,SEL,BG,style,fit,width
from runtime import clean,NAMES,DeskError

# Fixed executable, no shell, no history, no transcript logging, no takeover.
HERDR='/opt/homebrew/bin/herdr'
SGR=re.compile(rb'^\x1b\[<([0-9]{1,3});([0-9]{1,5});([0-9]{1,5})([mM])')
PASTE=b'\x1b[200~'
ENDPASTE=b'\x1b[201~'
F12=b'\x1b[24~'
CSI=b'\x1b['
HOME=b'\x02'
ROWS_LIMIT=140
COLS_LIMIT=380
def write_all(data):
    buf=memoryview(data)
    while buf:
        n=os.write(1,buf)
        buf=buf[n:]

class Channel:
    def __init__(self,pane,cols,lines):
        self.tid=pane['terminal_id']
        if not re.fullmatch(r'term_[A-Za-z0-9_-]{1,96}',self.tid):raise DeskError('bad_target')
        self.pane=pane
        self.width,self.height=self.size(cols,lines)
        self.proc=subprocess.Popen([HERDR,'terminal','session','control',self.tid,
            '--cols',str(self.width),'--rows',str(self.height)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,bufsize=0,close_fds=True)
        self.fd=self.proc.stdout.fileno()
        os.set_blocking(self.fd,False)
        self.inputfd=self.proc.stdin.fileno()
        os.set_blocking(self.inputfd,False)
        self.inqueue=b''
        self.buf=b''
        self.rest=b''
        self.deadline=0
        self.prefix=False
        self.paste=False
        self.ready=False
        self.since=time.monotonic()
        self.generation=0
        self.taps=[]
        self.status=''
        self.pending_size=False
        self.waiting=bytearray()
        self.bottom_row=lines
        self.last_footer=None
        self.x10btn=0
    @staticmethod
    def size(w,h):return max(10,min(w,COLS_LIMIT)),max(6,min(ROWS_LIMIT,h-1))
    def enqueue(self,method,**fields):
        if len(self.inqueue)>1024*1024:raise DeskError('overrun')
        self.inqueue+=json.dumps(dict(type='terminal.'+method,**fields),separators=(',',':')).encode()+b'\n'
        self.flush()
    def flush(self):
        while self.inqueue:
            try:written=os.write(self.inputfd,self.inqueue)
            except BlockingIOError:return
            self.inqueue=self.inqueue[written:]
    def input(self,raw):
        if not raw:return
        if not self.ready:
            if len(self.waiting)+len(raw)>65536:raise DeskError('overrun')
            self.waiting.extend(raw)
            return
        self.enqueue('input',bytes=base64.b64encode(raw).decode('ascii'))
    def resize(self,w,h):
        size=self.size(w,h)
        if (self.width,self.height)==size and h==self.bottom_row:return
        self.width,self.height=size
        self.bottom_row=h
        self.pending_size=True
        self.last_footer=None
        self.enqueue('resize',cols=self.width,rows=self.height)
    def footer(self,force=False):
        if not force and self.last_footer==(self.width,self.bottom_row,self.prefix):return b''
        self.last_footer=(self.width,self.bottom_row,self.prefix)
        out=['\x1b7',ESC+str(self.bottom_row)+';1H',style(INK,CARD),ESC+'2K']
        if self.prefix:
            buttons=[('回车 首页','home',MINT),('上一个','prev',BLUE),('下一个','next',BLUE),('Q 分离','end',PEACH)]
        elif self.width>=42:
            buttons=[('首页 Ctrl+B↵' if self.width>=57 else '首页 ^B↵','home',MINT),('Esc','escape',INK),('Tab','tab',INK),('↑','up',BLUE),('↓','down',BLUE),('回车','return',LILAC)]
        else:
            buttons=[('首页','home',MINT),('Esc','escape',INK),('↑','up',BLUE),('↓','down',BLUE),('↵','return',LILAC)]
        self.taps=[]
        total=self.width
        bonus=5 if self.width>=42 and not self.prefix else 0
        left=0
        for i,(txt,act,tone) in enumerate(buttons):
            right=bonus+(total-bonus)*(i+1)//len(buttons)
            gap=1 if i<len(buttons)-1 else 0
            cell=right-left-gap
            label=fit(txt,cell)
            pad=max(0,(cell-width(label))//2)
            out.append(ESC+str(self.bottom_row)+';'+str(left+1)+'H'+style(tone,SEL if not i else CARD,True)+' '*pad+label+' '*max(0,cell-pad-width(label)))
            self.taps.append((left,right,act))
            left=right
        out+=['\x1b[0m','\x1b8']
        return ''.join(out).encode()
    def drain(self):
        # Bounded read batches keep keyboard events responsive during fast output.
        pending=0
        eof=False
        while pending<384*1024:
            try:chunk=os.read(self.fd,65536)
            except BlockingIOError:break
            if not chunk:
                eof=True
                break
            self.buf+=chunk;pending+=len(chunk)
        if len(self.buf)>12*1024*1024:raise DeskError('badframe')
        lines=self.buf.split(b'\n')
        self.buf=lines.pop()
        out=[]
        for raw in lines:
            if not raw:continue
            msg=json.loads(raw)
            if msg.get('type')=='terminal.closed':raise DeskError('closed')
            if msg.get('type')!='terminal.frame' or msg.get('encoding')!='ansi':continue
            if (msg.get('width'),msg.get('height'))!=(self.width,self.height):continue
            if not self.ready and not msg.get('full'):continue
            data=base64.b64decode(msg['bytes'],validate=True)
            first=not self.ready
            self.ready=True
            if self.pending_size and msg.get('full'):
                out=[b'\x1b[0m\x1b[2J']
                self.pending_size=False
            if first:out.append(b'\x1b[0m\x1b[2J')
            # The controller gives filtered ANSI for only this pane, leaving our bottom row free.
            out.append(data)
            if first or msg.get('full'):
                out.append(self.footer(True))
            self.generation+=1
        if out:write_all(b''.join(out))
        if eof:raise DeskError('badframe' if self.buf else 'closed' if self.ready else 'busy')
        if self.ready and self.waiting:
            self.input(self.waiting)
            self.waiting.clear()
    def mouse(self,b,x,y,pressed):
        if x<0 or y<0 or x>=self.width or y>=self.bottom_row:return
        if y==self.bottom_row-1:
            if not pressed or b!=0:return
            action=next((a for lo,hi,a in self.taps if lo<=x<hi),None)
            self.prefix=False
            if action in ('home','end','prev','next'):return action
            self.input({'tab':b'\t','escape':b'\x1b','up':b'\x1b[A','down':b'\x1b[B','return':b'\r'}.get(action,b''))
        elif b in (64,65):
            self.enqueue('scroll',direction='up' if b==64 else 'down',lines=3)
        elif b&3 in (0,1,2):
            self.enqueue('mouse',action='drag' if b&32 else 'down' if pressed else 'up',
                     button=['left','middle','right'][b&3],column=x,row=y,
                     modifiers=((b&4)>>2)|((b&16)>>3)|((b&8)>>1))
    def process(self,raw,expiring=False):
        # Prefix and mouse framing only. All other data, including split UTF-8, is passed verbatim.
        raw=self.rest+raw
        self.rest=b''
        def retain(s,wait=.012):
            self.rest=s;self.deadline=time.monotonic()+wait
        while raw:
            if self.paste:
                stop=raw.find(ENDPASTE)
                if stop<0:
                    tail=0
                    if not expiring:
                        for n in range(1,min(len(ENDPASTE),len(raw)+1)):
                            if raw.endswith(ENDPASTE[:n]):tail=n
                    self.input(raw[:-tail] if tail else raw)
                    if tail:retain(raw[-tail:],.6)
                    return
                stop+=len(ENDPASTE);self.input(raw[:stop]);raw=raw[stop:];self.paste=False;continue
            if self.prefix:
                k=raw[:1];raw=raw[1:];self.prefix=False
                if k in (b'\r',b'\n',b'h',b'1'):return 'home'
                if k==b'q':return 'end'
                if k in (b'n',b'p'):return 'next' if k==b'n' else 'prev'
                if k==HOME:self.input(HOME)
                elif k==b'\x1b' and raw:
                    raw=k+raw
                    continue
                write_all(self.footer(True));continue
            if raw.startswith(HOME):
                self.prefix=True;raw=raw[1:];write_all(self.footer(True));continue
            if raw[0]!=27:
                idx=min((n for n in (raw.find(b'\x1b'),raw.find(HOME)) if n>=0),default=len(raw))
                self.input(raw[:idx]);raw=raw[idx:];continue
            if raw.startswith(PASTE):
                self.paste=True;self.input(PASTE);raw=raw[len(PASTE):];continue
            if raw.startswith(F12):return 'home'
            if raw.startswith((b'\x1b[I',b'\x1b[O')):
                raw=raw[3:];continue
            if raw.startswith(b'\x1b[M'):
                if len(raw)<6:
                    if not expiring:retain(raw,.25)
                    return
                btn,x,y=raw[3]-32,raw[4]-33,raw[5]-33
                raw=raw[6:]
                if btn<0:continue
                down=(btn&3)!=3
                if down and btn<32:self.x10btn=btn
                act=self.mouse(btn if down else self.x10btn,x,y,down)
                if act:return act
                continue
            if raw.startswith(b'\x1b[<'):
                m=SGR.match(raw)
                if m:
                    raw=raw[m.end():]
                    result=self.mouse(int(m[1]),int(m[2])-1,int(m[3])-1,m[4]==b'M')
                    if result:return result
                    continue
                if not expiring and len(raw)<32:retain(raw,.25);return
                # Incomplete mouse syntax cannot be useful input to a shell.
                return
            if not expiring and any(s.startswith(raw) for s in (PASTE,b'\x1b[<',b'\x1b[M',F12,b'\x1b[I',b'\x1b[O')):
                retain(raw,.015 if len(raw)==1 else .08);return
            self.input(raw[:1]);raw=raw[1:]
    def close(self):
        if self.proc.poll() is None:
            try:self.enqueue('release')
            except (OSError,DeskError):pass
        for f in (self.proc.stdin,self.proc.stdout):
            try:f.close()
            except OSError:pass
        try:self.proc.wait(timeout=.22)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:self.proc.wait(timeout=.32)
            except subprocess.TimeoutExpired:
                self.proc.kill();self.proc.wait()
        self.waiting.clear()
        self.buf=self.rest=self.inqueue=b''
