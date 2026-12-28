import sys,os,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desk'))
import handheld as m,stream
frames=[(b'\x1b[M A0',[('mouse',(0,32,15))]),(b'\x1b[M#A0',[]),(b'\x1b[<0;33;16M',[('mouse',(0,32,15))]),(b'\x1b[<0;33;16m',[]),(b'\x1b[M \xa5\x85',[('mouse',(0,132,100))]),('我'.encode(),[('key','我')]),(b'\x1b[200~A\x1b[M x0\x1b[201~',[('paste','A\x1b[M x0')]),(b'\x1b[200~\x1b[<0;1;2M\x1b[201~',[('paste','\x1b[<0;1;2M')])]
for raw,expected in frames:
 for split in range(len(raw)+1):
  d=m.PhoneDecoder()
  result=d.feed(raw[:split])+d.feed(raw[split:])
  assert result==expected,(raw,split,expected,result)
 d=m.PhoneDecoder()
 result=sum((d.feed(bytes([b])) for b in raw),[])
 assert result==expected,(raw,expected,result)
print("X10 + SGR, arbitrary packet boundaries, UTF-8, protected paste OK")
class Harness:
 process=stream.Channel.process
 def __init__(self):
  self.paste=False;self.rest=b'';self.prefix=False;self.x10btn=0;self.data=b'';self.pos=[]
 def input(self,raw):self.data+=raw
 def mouse(self,*args):self.pos.append(args)
for raw,exp in frames[:4]:
 h=Harness()
 for b in raw:h.process(bytes([b]))
 assert len(h.pos)==1 and h.pos[0][1:3]==(32,15) and not h.data
for raw,_ in frames[-3:]:
 h=Harness()
 for b in raw:h.process(bytes([b]))
 assert not h.pos and h.data==raw
print('Terminal input stays separate from click coordinates OK')
