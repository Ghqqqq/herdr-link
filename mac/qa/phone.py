"""Menu and supervisor recovery without launching an app or opening a real socket."""
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

MAC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MAC/"desktop/desk"))
import phone_link


class Recovery(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(home), HERDR_DESK_STATE=str(home)))
        self.link = link = phone_link.PhoneLink()
        self.addCleanup(link.close)
        link._root.mkdir(parents=True)
        link._app.mkdir(parents=True)
        link._can_start = True
        self.launch = self.enterContext(patch.object(phone_link.subprocess, "run"))
        self.sock = self.enterContext(patch.object(phone_link.socket, "socket")).return_value.__enter__.return_value
        self.sock.connect.side_effect = [None]+[OSError()]*1000
        self.sock.recv.side_effect = [b'{"type":"state","state":"Running"}\n', b'']

    def outage(self, loops=30, on_wait=None):
        now = 0
        base = phone_link.time.time()
        attempts = []
        def wait(readers, writers, errors, timeout):
            nonlocal now
            if self.sock in readers:
                if not self.link._commands.empty():
                    return [self.link._io], [], []
                return [self.sock], [], []
            now += timeout
            if on_wait:on_wait(now)
            if self.sock.connect.call_count >= loops:self.link._stopped = True
            return [], [], []
        def launch(*args, **kwargs):
            attempts.append(now)
            os.utime(self.link._stamp,(base+now,base+now))
            return subprocess.CompletedProcess(args, 0)
        self.launch.side_effect = launch
        with patch.object(phone_link.select, "select", wait), patch.object(phone_link.time, "monotonic", lambda: now), \
                patch.object(phone_link.time, "time", lambda: base+now):
            self.link._supervise()
        return attempts

    def test_crash_recovers_after_shared_cooldown(self):
        self.link._stamp.parent.mkdir(exist_ok=True)
        self.link._stamp.write_bytes(b'1')
        attempts = self.outage(42)
        self.assertEqual(len(attempts), 3)
        self.assertGreaterEqual(attempts[0], 60)
        self.assertLess(attempts[0], 66)
        self.assertTrue(all(round(b-a, 3)>=60 for a,b in zip(attempts, attempts[1:])))

    def test_quit(self):
        self.sock.recv.side_effect = [b'{"type":"state","state":"Running"}\n{"type":"quit"}\n', b'']
        self.assertEqual(self.outage(), [])

    def test_quit_before_first_snapshot(self):
        self.sock.recv.side_effect = [b'{"type":"quit"}\n', b'']
        self.assertEqual(self.outage(), [])

    def test_quit_after_stale_replay_in_same_read(self):
        state = b'{"type":"state","state":"Running","progress":5}\n'
        self.sock.recv.side_effect = [state, b'', state+b'{"type":"quit"}\n', b'']
        with patch.object(phone_link.select, "select", return_value=([self.sock], [], [])), \
                patch.object(phone_link.time, "monotonic", return_value=0) as clock:
            self.link._serve(self.sock, 1)
            self.link._publish()
            clock.return_value = 36
            self.assertTrue(self.link._serve(self.sock, 2))
            self.assertFalse(self.link._latest[0])

    def test_quit_during_childless_cooldown(self):
        stamp = self.link._stamp
        stamp.parent.mkdir(exist_ok=True)
        stamp.write_bytes(b'1')
        def quit(now):
            if now >= 15:
                stamp.with_name("phone-quit").touch()
        self.assertEqual(self.outage(42, quit), [])

    def test_replay_across_reconnects_is_not_online(self):
        self.sock.connect.side_effect = None
        now = 0
        seen = []
        publish = self.link._publish
        def observe(conn=0, state=None):
            if conn and not self.link._latest[0]:seen.append((conn, now))
            publish(conn, state)
        def wait(readers, writers, errors, timeout):
            nonlocal now
            if self.sock in readers:
                now += min(15, timeout) if self.link._latest[0] else 0
                return ([self.sock] if timeout > 15 or not self.link._latest[0] else []), [], []
            now += timeout
            if now >= 145:self.link._stopped = True
            return [], [], []
        def recv(size):
            generation = b'old' if now < 106 else b'new'
            return b'{"type":"state","state":"Running","progress":1,"generation":"'+generation+b'"}\n'
        self.sock.recv.side_effect = recv
        self.link._publish = observe
        with patch.object(phone_link.select, "select", wait), patch.object(phone_link.time, "monotonic", lambda: now):
            self.link._supervise()
        self.assertEqual([at for _, at in seen if at < 106], [0])
        self.assertTrue(any(106 <= at < 112 for _, at in seen))
        self.assertTrue(self.launch.called)
        self.assertLess(self.sock.connect.call_count, 40)

    def test_closed(self):
        (self.link._root/"closed").touch()
        self.assertEqual(self.outage(), [])

    def test_close_lost_before_host_receives_it(self):
        marker = self.link._root/"closed"
        publish = self.link._publish
        def close_on_connect(conn=0, state=None):
            publish(conn, state)
            if conn:
                self.assertTrue(self.link.pump())
                self.link.close_service()
        saved = []
        def broken(raw):
            saved.append(marker.exists())
            raise BrokenPipeError()
        self.link._publish = close_on_connect
        self.sock.sendall.side_effect = broken
        self.assertEqual(self.outage(), [])
        self.assertEqual(saved, [True])
        self.assertEqual(marker.read_bytes(), b"")
        self.assertTrue(self.link._latest[2])

    def test_installing(self):
        fd = os.open(self.link._root.parent, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.outage(), [])

    def test_repeated_heartbeat_is_not_progress(self):
        self.sock.recv.side_effect = [b'{"type":"state","state":"Running","progress":5}\n']*10+[b'']
        now = 0
        def wait(*args):
            nonlocal now
            now += 15
            return [self.sock], [], []
        with patch.object(phone_link.select, "select", wait), patch.object(phone_link.time, "monotonic", lambda: now):
            self.link._serve(self.sock, 1)
        self.assertLessEqual(self.sock.recv.call_count, 4)


class Menu(unittest.TestCase):
    def test_controller(self):
        # Exercise the real controller with an inert status bar, a fake clock and no process launches.
        source = (MAC/"phone/swift/main.swift").read_text().split("let app = NSApplication.shared")[0]
        def replace_body(method, body):
            nonlocal source
            i = source.index("{", source.index("private func "+method+"("))
            j = source.index("\n    }", i)
            source = source[:i+1]+body+source[j:]
        replace_body("sync", "")
        # Keep the real startup checks. Stop at the point that would create a child.
        i = source.index("let p = Process(), i = Pipe(), o = Pipe()")
        source = source[:i]+"_ = exe; starts += 1"+source[source.index("\n    }", i):]
        i = source.index("bar = NSStatusBar.system")
        source = source[:i]+source[source.index("bar.menu = menu",i)+len("bar.menu = menu"):]
        source = source.replace("NSApp.terminate(nil)", "stopped = true")
        source = source.replace("child?.isRunning == true, ", "")
        source = source.replace("ProcessInfo.processInfo.systemUptime", "nowForTest")
        source = source.replace("DispatchQueue.main.asyncAfter", "TimerForTest.after")
        source += r"""
var nowForTest = 0.0
var starts = 0
struct TimerForTest {
    static var pending: (DispatchTime, DispatchWorkItem)?
    static func after(deadline: DispatchTime, execute: DispatchWorkItem) { pending = (deadline, execute) }
    static func after(deadline: DispatchTime, execute: @escaping () -> Void) { fatalError() }
}
func NSHomeDirectory() -> String { CommandLine.arguments[1] }
extension Controller {
    func check(_ what: String) {
        var next = PeerStatus()
        next.state = "Running"
        next.chosen = "one"
        let event = Notification(name: Notification.Name("test"))
        if what == "quit" {
            failed("test")
            applicationWillTerminate(event)
            TimerForTest.pending?.1.perform()
            precondition(starts == 0)
        } else if what == "retryAfterEnd" {
            failed("test")
            TimerForTest.pending?.1.perform()
            if starts != 0 { exit(4) }
        } else if what == "automatic" || what == "explicit" {
            applicationDidFinishLaunching(event)
            if starts != (what == "automatic" ? 0 : 1) { exit(4) }
        } else if what == "send" {
            update(next)
            input = Pipe()
            send("allow", next.chosen)
            send("pause")
            try! input!.fileHandleForWriting.close()
            let raw = input!.fileHandleForReading.readDataToEndOfFile()
            let sent = String(data: raw, encoding: .utf8)!.split(separator: "\n")
            precondition(sent.count == 2)
            for line in sent {
                let command = try! JSONDecoder().decode([String:String].self, from: Data(line.utf8))
                precondition(command["expected"] == "one")
            }
        } else if what == "warning" {
            next.info = "本次访问已停止，但重启后授权可能恢复。"
            update(next)
            update(next)
            precondition(title.contains("重启"))
            next.info = "未能保存更改，已移除原有授权。请检查文件权限。"
            update(next)
            precondition(title.contains("未能保存"))
            closing = true
            next.info = "网络策略未能保存，请检查文件权限。"
            update(next)
            precondition(closing)
            next.info = "无法保存关闭状态，已暂停接入。请检查文件权限。"
            update(next)
            precondition(!closing && title.contains("未能关闭"))
        } else {
            for seconds in [1, 3, 10, 587] {
                TimerForTest.pending = nil
                failed("test")
                guard let (when, work) = TimerForTest.pending else { exit(2) }
                let delay = Double(when.uptimeNanoseconds-DispatchTime.now().uptimeNanoseconds)/1e9
                precondition(abs(delay-Double(seconds)) < 0.25)
                nowForTest += Double(seconds)
                if seconds == 587 && what == "stop" { stopped = true }
                if seconds == 587 && what == "close" { closing = true }
                work.perform()
            }
            precondition(starts == (what == "retry" ? 4 : 3))
        }
    }
}
let controller = Controller()
controller.check(CommandLine.arguments[2])
"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base/"main.swift").write_text(source)
            subprocess.run(["swiftc", "-module-cache-path", base/"cache", base/"main.swift", "-o", base/"check"],
                           check=True, timeout=60)
            for case in ("send", "warning", "retry", "stop", "close", "quit", "closed"):
                with self.subTest(case=case):
                    home = base/case
                    root = home/".config/herdr/iphone-net"
                    root.mkdir(parents=True)
                    def run(*args):
                        result = subprocess.run([base/"check", home, *args], capture_output=True, text=True, timeout=5)
                        self.assertEqual(result.returncode, 0, result.stderr[:200])
                    if case == "closed":
                        marker = root/"closed"
                        marker.touch()
                    else:
                        run(case)
                        marker = root.parent/"desk-state/phone-quit"
                    if case in ("quit", "closed"):
                        self.assertTrue(marker.exists())
                        self.assertEqual((root/"closed").exists(), case == "closed")
                        run("automatic", "--automatic")
                        run("automatic", "--requested", "1")
                        run("retryAfterEnd")
                        self.assertTrue(marker.exists())
                        with patch.dict(os.environ, HOME=str(home), HERDR_DESK_STATE=str(home)), \
                                patch.object(phone_link.subprocess, "run") as launch:
                            link = phone_link.PhoneLink()
                            try:
                                self.assertFalse(link._launch(False))
                                launch.assert_not_called()
                                if case == "quit":
                                    current = marker.read_bytes()
                                    self.assertTrue(current)
                                    marker.write_bytes(b"previous login")
                                    self.assertTrue(link._launch(False))
                                    launch.assert_called_once()
                                    marker.write_bytes(current)
                            finally:
                                link.close()
                        # The home names the markers that it has seen, never a time.
                        seen = [phone_link._marker(p) for p in (root/"closed", root.parent/"desk-state/phone-quit")]
                        run("explicit", "--requested", ",".join(seen))
                        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
