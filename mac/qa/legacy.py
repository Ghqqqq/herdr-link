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

import base64,json,tempfile,threading,unittest
from types import SimpleNamespace
from unittest.mock import patch
import accounts,desk,phone_api,runtime as rt
rt.SOCK='/nonexistent/herdr.sock'


def sessions(n=3,agent=None):
    panes=[dict(pane_id=f'p{i}',terminal_id=f'term_{i}',workspace_id='w',tab_id='t',
                agent=agent,agent_status='working',cwd='/tmp') for i in range(n)]
    return dict(workspaces=[],tabs=[],panes=panes,focused_pane_id='p0')


class Menu(unittest.TestCase):
    def setUp(self):
        self.s=sessions()
        self.calls=[]
        ui=SimpleNamespace(poll=lambda:None,items=lambda kind:[])
        for module in (desk,m,phone_api):
            self.enterContext(patch.object(module,'link_status',return_value={}))
            self.enterContext(patch.object(module,'snapshot',lambda:self.s))
        for module in (desk,phone_api):
            self.enterContext(patch.object(module,'Manager',return_value=ui))
        self.enterContext(patch.object(desk,'api',lambda *a,**kw:self.calls.append((a,kw))))
        self.enterContext(patch.object(rt,'api',side_effect=AssertionError('unexpected request')))
        self.enterContext(patch.object(m.os,'get_terminal_size',return_value=os.terminal_size((48,24))))
        self.enterContext(patch.object(m.Canvas,'paint',return_value=None))
        self.menu=m.Handheld()
        self.menu.choose=lambda pid:self.calls.append(pid)
        self.menu.start=lambda *args:self.calls.append(args)
        self.refresh()

    def refresh(self):
        self.menu.refresh()
        self.menu.draw()

    def send(self,raw):
        self.menu.menu_input(self.menu.decoder.feed(raw))

    def test_usage_windows(self):
        now=1800000000
        key="11111111-1111-4111-8111-111111111111"
        with tempfile.TemporaryDirectory() as tmp,patch.object(time,'time',return_value=now) as clock:
            root=Path(tmp)
            (root/'accounts.json').write_text(json.dumps(dict(accounts=[dict(id=key)],activeAccountID=key)))
            usage=dict(remainingPercent=71,resetsAt=(now+5)*1000,fiveHourRemainingPercent=0,fiveHourResetsAt=now+1)
            (root/'usage-cache.json').write_text(json.dumps(dict(entries=[
                dict(profileID=key,fetchedAt=now*1000,usage=usage)])))
            (root/'subscription-cache.json').write_text(json.dumps([
                dict(profileID=key,value=dict(planType="pro",activeUntil=now+3))]))
            manager=accounts.Manager(root)
            self.assertEqual(manager.current()['fetched'],now)
            for elapsed,want in ((0,[71,0]),(1,[71,None]),(5,[None,None])):
                clock.return_value=now+elapsed
                row=manager.current()
                self.assertEqual([amount for _,amount,_ in accounts.windows(row)],want)
                self.assertFalse(accounts.weekly_only(row))
            self.assertFalse(manager.current()['plan'])

            clock.return_value=now
            page=accounts.Accounts(manager,self.menu)
            items=page.items
            def crossing():
                rows=items()
                clock.return_value=now+5
                return rows
            with patch.object(page,'items',side_effect=crossing) as read:
                m.mobile.quota(m.Canvas(48,24),page)
                read.assert_called_once_with()
            self.assertEqual(page.selected,key)
            self.assertIsNone(page.chosen()['usage'].get('remainingPercent'))

    def test_partial_eof(self):
        for ending in (b'',b'{"type":"terminal.fr'):
            with self.subTest(tail=len(ending)):
                ch=stream.Channel.__new__(stream.Channel)
                ch.fd,writer=os.pipe()
                self.addCleanup(os.close,ch.fd)
                os.set_blocking(ch.fd,False)
                ch.width,ch.height=40,20
                ch.ready=True
                ch.buf=b''
                ch.generation=0
                ch.pending_size=False
                ch.waiting=bytearray()
                frame=dict(type='terminal.frame',encoding='ansi',width=40,height=20,bytes=base64.b64encode(b'last').decode())
                os.write(writer,json.dumps(frame).encode()+b'\n'+ending)
                os.close(writer)
                with patch.object(stream,'write_all') as output,patch.object(os,'read',wraps=os.read) as read:
                    with self.assertRaisesRegex(rt.DeskError,'closed|badframe'):
                        for _ in range(5):ch.drain()
                    self.assertLessEqual(read.call_count,2)
                    output.assert_called_once_with(b'last')

    def test_split_taps(self):
        for mode in ('same','removed','replaced','resized'):
            for protocol in ('sgr','x10'):
                with self.subTest(mode=mode,protocol=protocol):
                    self.s=sessions()
                    self.menu.size=os.terminal_size((48,24))
                    self.refresh()
                    x,y,*_=next(hit for hit in self.menu.last.hits if hit[-1]=='go:p1')
                    raw=f'\x1b[<0;{x+1};{y+1}M'.encode() if protocol=='sgr' else b'\x1b[M '+bytes([x+33,y+33])
                    for split in range(1,len(raw)):
                        self.calls.clear()
                        self.s=sessions()
                        self.menu.size=os.terminal_size((48,24))
                        self.refresh()
                        self.send(raw[:split])
                        if mode=='removed':self.s['panes'].pop(1)
                        if mode=='replaced':self.s['panes'][1]['terminal_id']='term_other'
                        if mode=='resized':self.menu.size=os.terminal_size((49,24))
                        self.refresh()
                        self.send(raw[split:])
                        self.assertEqual(self.calls,['p1'] if mode=='same' else [],split)

    def test_late_mouse_bytes_are_not_shortcuts(self):
        with patch.object(time,'monotonic',return_value=20) as clock:
            for start,end in ((b'\x1b[M  ',b'T'),(b'\x1b[<0;2;',b'3M')):
                self.send(start)
                clock.return_value+=1
                self.menu.menu_input(self.menu.decoder.expire())
                self.assertFalse(self.menu.decoder.pending)
                self.send(end)
                self.assertEqual(self.calls,[])
                self.assertFalse(self.menu.view)
            self.send(b'T')
            self.assertEqual(len(self.calls),1)

    def test_rename_disappearance(self):
        for replaced in (False,True):
            with self.subTest(replaced=replaced):
                self.calls.clear()
                self.s=sessions()
                self.refresh()
                self.menu.begin_rename('p1')
                self.send(b'x')
                if replaced:self.s['panes'][1]['terminal_id']='term_other'
                else:self.s['panes'].pop(1)
                self.refresh()
                self.send(b'T\r')
                self.assertEqual(self.calls,[])
                self.assertEqual(self.menu.draft,'xT')
                self.send(b'\x03')
                self.assertFalse(self.menu.renaming)
        self.menu.begin_rename('p0')
        self.send(b'y\r')
        self.assertEqual(self.calls,[(('pane.rename',),dict(pane_id='p0',label='y'))])

    def test_save_checks_new_snapshot(self):
        self.menu.begin_rename('p1')
        self.s=sessions()
        self.s['panes'][1]['terminal_id']='term_other'
        self.send(b'name\r')
        self.assertEqual(self.calls,[])

    def test_split_paste(self):
        start,end=b'\x1b[200~',b'\x1b[201~'
        raw=start+b'TC\r'+end
        with patch.object(time,'monotonic',return_value=20) as clock:
            for i in range(1,len(raw)):
                self.send(raw[:i])
                clock.return_value+=.025
                self.menu.menu_input(self.menu.decoder.expire())
                self.send(raw[i:])
                self.assertEqual(self.calls,[],i)
            self.send(start+b'T'+end)
            self.assertEqual(len(self.calls),1)
            self.calls.clear()
            self.send(start+b'T\r'+end)
            self.assertEqual(self.calls,[])

    def test_rename_escape_then_recovered_single_key_paste(self):
        tail=b'[200~T\x1b[201~'
        with patch.object(time,'monotonic',return_value=20) as clock:
            for split in range(1,len(tail)+1):
                self.menu.begin_rename('p1')
                self.send(b'\x1b')
                clock.return_value+=.025
                self.menu.menu_input(self.menu.decoder.expire())
                self.assertFalse(self.menu.renaming)
                self.send(tail[:split])
                self.send(tail[split:])
                self.assertEqual(self.calls,[],split)
            self.send(b'\x1b[200~T\x1b[201~')
            self.assertEqual(self.calls,[('t',False)])

    def test_unended_paste(self):
        with patch.object(time,'monotonic',return_value=20) as clock:
            self.send(b'\x1b[200~lost')
            clock.return_value+=3
            self.menu.menu_input(self.menu.decoder.expire())
            self.assertIn('Ctrl+C',self.menu.msg)
            self.send(b'\x1b')
            clock.return_value+=1
            self.menu.menu_input(self.menu.decoder.expire())
            self.send(b'TC\r')
            self.assertEqual(self.calls,[])
            clock.return_value+=3
            self.menu.menu_input(self.menu.decoder.expire())
            self.send(b'\x03')
            self.send(b'T')
            self.assertEqual(len(self.calls),1)

    def test_timed_out_paste_cannot_become_a_single_shortcut(self):
        with patch.object(time,'monotonic',return_value=20) as clock:
            for prefix in (b'\x1b[',b'\x1b[20',b'\x1b[200~'):
                self.send(prefix)
                clock.return_value+=3
                self.menu.menu_input(self.menu.decoder.expire())
                self.send(b'\x1b[200~'[len(prefix):]+b'T\x1b[201~')
                self.assertEqual(self.calls,[])
            self.send(b'\x1b[')
            clock.return_value+=3
            self.menu.menu_input(self.menu.decoder.expire())
            self.send(b'\x03')
            self.send(b'T')
            self.assertEqual(len(self.calls),1)

    def test_refresh_does_not_wait_for_processes(self):
        self.s=sessions(60,'codex')
        def slow(method,**params):
            self.assertEqual(method,'pane.process_info')
            time.sleep(.005)
            return dict(process_info={})
        client=phone_api.Client()
        self.addCleanup(client.reader.stop)
        client.ch=SimpleNamespace(tid='term_0',ready=True,input=self.calls.append)
        with patch.object(rt,'api',slow),patch.object(phone_api,'emit'):
            for refresh in (self.refresh,client.state):
                with self.subTest(refresh=refresh.__name__):
                    start=time.monotonic()
                    refresh()
                    if refresh==self.refresh:self.send(b'T')
                    else:client.action(dict(type='key',id='term_0',nonce='test',key='enter'))
                    elapsed=time.monotonic()-start
                    print(refresh.__name__,round(1000*elapsed,2),'ms')
                    self.assertLess(elapsed,.1)
            self.assertEqual(self.calls,[('t',False),b'\r'])
            for owner in (client,self.menu):
                owner.processes.worker.join(2)
                self.assertFalse(owner.processes.worker.is_alive())

    def test_no_periodic_process_probes(self):
        for mode,count in (('menu',50),('list',52),('attached',15)):
            with self.subTest(mode=mode),patch.object(phone_api,'emit'),patch.object(rt,'api',return_value=dict(process_info={})) as probe:
                owner=self.menu if mode=='menu' else phone_api.Client()
                if mode!='menu':self.addCleanup(owner.reader.stop)
                if mode=='attached':owner.ch=SimpleNamespace(tid='term_0',ready=True,input=self.calls.append)
                def finish():
                    owner.processes.worker.join(2)
                    self.assertFalse(owner.processes.worker.is_alive())
                for _ in range(count):
                    self.s=sessions(60,'codex')
                    if mode=='menu':owner.refresh()
                    else:owner.state()
                    finish()
                before=probe.call_count
                if mode=='menu':m.Handheld.start(owner,'c',False)
                else:owner.action(dict(type='refresh'))
                finish()
                if mode=='attached':
                    for i in range(60):owner.action(dict(type='key',id='term_0',nonce=str(i),key='enter'))
                print(mode,count,'snapshots',before,'probes, extra',probe.call_count-before)
                self.assertEqual((before,probe.call_count),(60,60))

    def test_probe_follows_only_new_agent_or_state(self):
        processes=rt.Processes()
        def refresh(**agent):
            s=sessions(1,'codex')
            s['agents']=[dict(pane_id='p0',terminal_id='term_0',**agent)]
            row=rt.collect(s,processes)[0]
            if processes.worker:processes.worker.join(1)
            return row['state']
        with patch.object(rt,'task_state',return_value='stopped') as probe:
            for info in ({},{'agent_status':'blocked'},{},{'name':'new'},
                         {'agent_session':dict(kind='id',value='next')},{'state_change_seq':4}):
                self.assertEqual(refresh(**info),info.get('agent_status','working'))
                self.assertEqual(refresh(**info),'stopped')
            self.assertEqual(probe.call_count,6)
            self.assertEqual(refresh(launch_pending=True),'booting')
            self.assertEqual(refresh(state_change_seq=4),'working')
            rt.collect(sessions(0),processes)
            self.assertEqual(refresh(state_change_seq=4),'working')
            self.assertEqual(probe.call_count,8)

    def test_inflight_result_after_disappearance(self):
        processes=rt.Processes()
        started=threading.Event()
        release=threading.Event()
        def delayed(p):
            self.calls.append(p['pane_id'])
            started.set()
            release.wait(1)
            return 'stopped'
        with patch.object(rt,'task_state',delayed):
            rt.collect(sessions(2,'codex'),processes)
            self.assertTrue(started.wait(1))
            rt.collect(sessions(0),processes)
            rt.collect(sessions(1,'codex'),processes)
            release.set()
            processes.worker.join(1)
            self.assertEqual(self.calls,['p0'])
            row=rt.collect(sessions(1,'codex'),processes)[0]
            processes.worker.join(1)
            self.assertEqual(row['state'],'working')

    def test_scan_budget(self):
        processes=rt.Processes()
        with patch.object(rt,'task_state',return_value='working') as probe:
            for count in (64,100,100):
                rt.collect(sessions(100,'codex'),processes)
                processes.worker.join(1)
                self.assertEqual(probe.call_count,count)

    def test_late_probe_is_for_one_terminal(self):
        self.s=sessions(2,'codex')
        done=threading.Event()
        def process(p):
            if p['pane_id']=='p1':done.set()
            return 'stopped'
        with patch.object(rt,'task_state',process):
            self.refresh()
            self.assertTrue(done.wait(1))
            self.menu.processes.worker.join(1)
            self.s=sessions(2,'codex')
            self.s['panes'][1]['terminal_id']='term_other'
            self.refresh()
            self.menu.processes.worker.join(1)
            self.assertEqual([p['state'] for p in self.s['panes']],['stopped','working'])


if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from panel import Panel
    from phone import Menu as PhoneMenu,Recovery
    unittest.main()
