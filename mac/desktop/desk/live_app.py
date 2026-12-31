"""Fugato Live in a terminal: reads in one thread, draws in the other. It never writes to a record, a worker or a pane."""
import os
import select
import signal
import termios
import threading
import time
import tty

from keys import Decoder
import live_page
from live_page import ACTIVE, View
from paint import ESC

BEAT = .7           # of the animals and of looking for news
REST = 2.5          # looking for news when nobody works
OUTPUTS = 3         # failed commands whose last lines are fetched by themselves
KEPT = 40           # outputs that are kept
LOGS = 4            # conversations of workers that are kept beside the open one
SLOW = .5           # seconds of reading after which the pane is asked again what it shows


class Reader(threading.Thread):
    """`source()` gives a `crew_live.Live`, a new one for another conversation, or None when the pane is gone."""

    def __init__(self, source, wake):
        super().__init__(name="live-reader", daemon=True)
        self.source, self.wake = source, wake
        self.lock = threading.Lock()
        self.turn = 0                       # goes up with every other conversation
        self.snapshot, self.logs, self.outputs = None, {}, {}
        self.chosen, self.asked = None, {}
        self.retries = {}
        self.cursors, self.pending = {}, None
        self.live, self.ended, self.problem = None, False, ""
        self.nudge = threading.Event()

    def want(self, chosen):
        if chosen != self.chosen:
            self.chosen = chosen
            self.nudge.set()

    def ask(self, worker, entry):
        with self.lock:
            key = worker, entry
            if key in self.asked or key in self.outputs:
                return
            self.asked[key] = None
            if len(self.asked) > KEPT:
                del self.asked[next(iter(self.asked))]
        self.nudge.set()

    def stop(self):
        self.ended = True
        self.nudge.set()

    def run(self):
        while not self.ended:
            try:
                news = self.look() or bool(self.problem)
                self.problem = ""
            except Exception as exc:        # a record that is half written, or a folder that is busy. The next look tries again
                news, self.problem = bool(not self.problem), type(exc).__name__
            if news or self.ended:
                self.wake()
            busy = self.snapshot and any(w["state"] in ACTIVE for w in self.snapshot["workers"])
            self.nudge.wait(BEAT if busy else REST)
            self.nudge.clear()
        if self.live:
            self.live.close()

    def current(self):
        """Whether the pane still shows the conversation that is read here. Another one empties the page at once."""
        live = self.source()
        if live is self.live and live is not None:
            return True
        old, self.live = self.live, live
        if old:
            old.close()
        with self.lock:
            self.turn += 1
            self.snapshot, self.logs, self.outputs = None, {}, {}
            self.asked.clear()
            self.retries.clear()
        self.cursors, self.pending, self.chosen = {}, None, None
        self.ended = self.ended or live is None
        self.wake()
        return False

    def look(self):
        """One round of reading. What took long is only shown when the pane has not moved on meanwhile."""
        self.current()
        if self.ended:
            return True
        news, live = False, self.live
        began = time.monotonic()

        def moved():
            nonlocal began
            if time.monotonic()-began <= SLOW:
                return False
            if hasattr(self.source, "check_at"):
                self.source.check_at = 0
            if not self.current():
                self.nudge.set()
                return True
            options.clear()
            began = time.monotonic()
            return False

        # poll sends each change only once. Keep it across a failed second
        # check, until current() confirms this handle or throws it away.
        options = {}
        if self.pending is None:
            self.pending = live.poll()
            if hasattr(live, "current_round"):
                options["current"] = live.current_round
        if moved():
            return True
        snapshot, self.pending = self.pending, None
        if snapshot is not None:
            with self.lock:
                self.snapshot = snapshot
            news = True
        if self.snapshot is None:
            return news
        self.forget({w["id"] for w in self.snapshot["workers"]} | {r["id"] for r in self.snapshot.get("rooms") or ()})
        chosen = self.chosen
        requests = []
        if any(r["id"] == chosen for r in self.snapshot.get("rooms") or ()):
            got = live.room(chosen, self.cursors.get(chosen), **options)
            if moved():
                return True
            news |= self.add(chosen, got, "posts", "number")
        elif any(w["id"] == chosen for w in self.snapshot["workers"]):
            got = live.log(chosen, self.cursors.get(chosen), **options)
            if moved():
                return True
            news |= self.add(chosen, got, "entries", "id")
            failed = [e for e in self.logs.get(chosen, ()) if e["kind"] == "command" and e.get("state") == "failed" and e.get("more")]
            requests = [(chosen, e["id"]) for e in failed[-OUTPUTS:]]
        with self.lock:
            requests.extend(self.asked)
        requests = dict.fromkeys(requests)
        self.retries = {k: v for k, v in self.retries.items() if k in requests}
        for worker, entry in requests:
            key = worker, entry
            if key in self.outputs or worker != chosen or not any(e.get("id") == entry and e.get("more") for e in self.logs.get(worker, ())):
                with self.lock:
                    self.asked.pop(key, None)
                continue
            after, delay = self.retries.get(key, (0, 0))
            if time.monotonic() < after:
                continue
            # Try the next ordinary read once, then leave a growing pause.
            self.retries[key] = time.monotonic()+delay, min(60, max(2*REST, 2*delay))
            result = live.output(worker, entry, **options)
            if moved():
                return True
            # Older readers also return an empty string when the file moved.
            if not result or not result.get("text") and not result.get("available"):
                continue
            del self.retries[key]
            text = result.get("text") or ""
            if result.get("truncated") and text:
                text = "…\n"+text
            with self.lock:
                self.asked.pop(key, None)
                self.outputs[key] = text
                while len(self.outputs) > KEPT:
                    del self.outputs[next(iter(self.outputs))]
            news = True
        return news

    def forget(self, there):
        """Of workers that are gone nothing stays, and of the others only the conversations looked at last."""
        with self.lock:
            for one in [k for k in self.logs if k not in there]+[k for k in self.logs if k != self.chosen][:-LOGS]:
                self.logs.pop(one, None)
                self.cursors.pop(one, None)
                self.drop(lambda worker, _, one=one: worker == one)

    def drop(self, gone):
        for cache in (self.outputs, self.retries):
            for key in [k for k in cache if gone(*k)]:
                del cache[key]

    def add(self, chosen, got, field, name):
        self.cursors[chosen] = got.get("cursor")
        fresh = got.get(field) or []
        if not fresh and not got.get("reset") and chosen in self.logs:
            return False
        with self.lock:
            before = {e[name]: e for e in self.logs.pop(chosen, ())}
            known = {} if got.get("reset") else dict(before)
            # One that is there keeps its place and takes the new state.
            known.update((e[name], e) for e in fresh)
            self.logs[chosen] = list(known.values())
            # What a command wrote belongs to this command and to this end of it.
            stay = {k for k, e in known.items() if e.get("more") and (
                e.get("revision") and e["revision"] == before.get(k, {}).get("revision")
                or not got.get("reset") and before.get(k) == e)}
            self.drop(lambda worker, entry: worker == chosen and entry not in stay)
        return True

class App:
    def __init__(self, source, size=None, clock=time.time, calm=False):
        self.view = View()
        self.view.calm = calm
        self.clock, self.size = clock, size or self.measure
        self.last, self.hits, self.focused, self.done = None, None, True, False
        self.pipe = os.pipe()
        for end in self.pipe:
            os.set_blocking(end, False)
        self.reader = Reader(source, self.wake)
        self.turn, self.fault = 0, ""

    def wake(self):
        try:
            os.write(self.pipe[1], b".")
        except (BlockingIOError, OSError):
            pass

    @staticmethod
    def measure():
        try:
            size = os.get_terminal_size(1)
            return size.columns, size.lines
        except OSError:
            return 60, 40

    def frame(self):
        w, h = self.size()
        with self.reader.lock:
            if self.reader.turn != self.turn:
                # Another conversation. Nothing of where the person was means anything there.
                self.turn, calm = self.reader.turn, self.view.calm
                self.view = View()
                self.view.calm = calm
            snapshot = self.reader.snapshot or dict(host="", workers=[], rooms=[], run=None, tokens=None, reading=True)
            chosen = live_page.pick(snapshot, self.view)
            if chosen != self.view.chosen:
                self.view.chosen = chosen
                self.view.follow()
                self.view.open.clear()
            self.reader.want(chosen)
            log, self.view.outputs = self.reader.logs.get(chosen), dict(self.reader.outputs)
            self.view.problem = self.reader.problem
        self.view.reading = log is None
        self.snapshot, self.log = snapshot, log or []
        try:
            page, self.fault = live_page.compose(snapshot, self.log, self.view, w, h, int(self.clock()*1000), picked=True), ""
        except Exception as exc:            # a record of a shape that nobody has seen yet must not end the page
            self.fault = repr(exc)
            page = live_page.sorry(w, h)
        self.hits = page
        self.visible_outputs()
        return page

    def visible_outputs(self):
        if self.view.open and self.hits and not self.view.goal:
            visible = {act[5:] for *_, act in self.hits.hits if act.startswith("open:")}
            visible &= self.view.open
            ids = [e["id"] for e in self.log if e.get("more") and e.get("id") in visible]
            for entry in ids[-(KEPT-OUTPUTS):]:
                self.reader.ask(self.view.chosen, entry)

    # ---------- keys and clicks ----------

    def ids(self):
        return [one["id"] for one in live_page.order(self.snapshot, self.view)]

    def choose(self, one):
        if one is not None:
            self.view.steered = True
            self.view.goal = False
            if self.view.past and any(w["id"] == one for w in live_page.listed(self.snapshot, self.view)[0]):
                self.view.past = False
            if one != self.view.chosen:
                self.view.chosen = one
                self.view.follow()
                self.view.open.clear()

    def step(self, by):
        ids = self.ids()
        if ids:
            at = ids.index(self.view.chosen) if self.view.chosen in ids else 0
            self.choose(ids[max(0, min(len(ids)-1, at+by))])

    def scroll(self, by):
        """Up is positive. Whoever leaves the end is told later how much has come."""
        if not self.view.back and by > 0 and self.log:
            self.view.seen = self.log[-1].get("id", self.log[-1].get("number"))
        self.view.back, self.view.anchor = max(0, self.view.back+by), None
        self.view.beginning = None
        if not self.view.back:
            self.view.follow()

    def act(self, act):
        page = max(3, self.size()[1]//3)
        if act == "quit":
            self.done = True
        elif act == "next":
            self.step(1)
        elif act == "page":
            self.scroll(-page if self.view.back else page)
        elif act == "end":
            self.view.follow()
        elif act == "goal":
            self.view.goal = not self.view.goal
            self.view.follow()
            if self.view.goal:
                self.view.back = 10**6      # it is read from its beginning
        elif act == "clear":
            self.view.cleared |= {live_page.result(one) for one in live_page.listed(self.snapshot, self.view)[1]}
        elif act == "past" and self.view.next_past is not None:
            self.view.past = True
            self.choose(self.view.next_past)
        elif act == "all":
            if self.view.open:
                self.view.open.clear()
            else:
                self.view.open |= {e["id"] for e in self.log if "id" in e} | {"run:"+e["id"] for e in self.log if e.get("kind") in ("command", "tool")}
                self.visible_outputs()
        elif act and act.startswith("pick:"):
            self.choose(act[5:])
        elif act and act.startswith("open:"):
            self.unfold(act[5:])

    def unfold(self, entry):
        self.view.open ^= {entry}
        found = next((e for e in self.log if e.get("id") == entry), None)
        if entry in self.view.open and found and found.get("more"):
            self.reader.ask(self.view.chosen, entry)

    def key(self, k):
        page = max(3, self.size()[1]//3)
        moves = {"up": lambda: self.step(-1), "k": lambda: self.step(-1), "down": lambda: self.step(1), "j": lambda: self.step(1),
                 "pageup": lambda: self.scroll(page), "b": lambda: self.scroll(page), "pagedown": lambda: self.scroll(-page), " ": lambda: self.act("page"),
                 "end": lambda: self.act("end"), "G": lambda: self.act("end"), "home": lambda: self.scroll(10**6),
                 "g": lambda: self.act("goal"), "c": lambda: self.act("clear"), "e": lambda: self.act("all"),
                 "q": lambda: self.act("quit"), "esc": lambda: self.act("quit"), "enter": lambda: self.act("all")}
        moves.get(k.lower() if k in ("E", "C", "Q") else k, lambda: None)()

    def take(self, events):
        for kind, value, *_ in events:
            if kind == "key":
                self.key(value)
            elif kind == "focus":
                self.focused = bool(value)
            elif kind == "mouse":
                button, x, y = value[:3]
                if button in (64, 65):
                    self.wheel(x, y, 1 if button == 64 else -1)
                elif button == 0 and self.hits:
                    self.act(self.hits.click(x, y))

    def wheel(self, x, y, up):
        """Over the list it moves the choice, below it the conversation."""
        act = self.hits.click(x, y) if self.hits else None
        if act and act.startswith("pick:"):
            self.step(-up)
        else:
            self.scroll(3*up)

    # ---------- the loop ----------

    def beat(self, now):
        """The time of the next picture that comes by itself, or None when nothing moves."""
        busy = any(w["state"] in ACTIVE for w in self.snapshot["workers"])
        if not busy:
            return None
        return now+(BEAT if self.focused and not self.view.calm else 5)

    def draw(self, turned=False):
        page = self.frame()
        shown = page.turn(self.view.frame) if page.spins and not self.view.calm else page
        out = Buffer()
        shown.paint(self.last, out)
        self.last = shown
        return out.text

    def run(self, events=None, closing=None):
        saved = termios.tcgetattr(0)
        decoder = Decoder()
        old = signal.set_wakeup_fd(self.pipe[1], warn_on_full_buffer=False)
        signal.signal(signal.SIGWINCH, lambda *_: None)
        tty.setraw(0)
        self.reader.start()
        try:
            put(ESC+"?1049h"+ESC+"?25l"+ESC+"?7l"+ESC+"?1000h"+ESC+"?1006h"+ESC+"?1004h")
            put(self.draw())
            due = self.beat(time.monotonic())
            size = self.size()
            inputs = [0, self.pipe[0]]+([events] if events else [])
            if closing and closing():
                return
            while not self.done and not self.reader.ended:
                waits = [t for t in (due, decoder.deadline if decoder.pending else None) if t is not None]
                left = max(.001, min(waits)-time.monotonic()) if waits else None
                ready, _, _ = select.select(inputs, [], [], left)
                if events in ready:
                    events.control(None, 1, 0)
                    if closing():
                        break
                    if len(ready) == 1:
                        continue
                if self.pipe[0] in ready:
                    os.read(self.pipe[0], 4096)
                if 0 in ready:
                    raw = os.read(0, 8192)
                    if not raw:
                        break
                    self.take(decoder.feed(raw))
                elif decoder.pending:
                    self.take(decoder.expire())
                now = time.monotonic()
                if due is not None and now >= due:
                    self.view.frame += self.focused
                    due = None
                if self.size() != size:
                    size, self.last = self.size(), None
                put(self.draw())
                due = due or self.beat(now)
        except OSError:
            pass            # the terminal is gone
        finally:
            self.reader.stop()
            signal.set_wakeup_fd(old)
            try:
                put(ESC+"?1004l"+ESC+"?1006l"+ESC+"?1000l"+ESC+"?7h"+ESC+"?25h"+ESC+"?1049l")
                termios.tcsetattr(0, termios.TCSADRAIN, saved)
            except (OSError, termios.error):
                pass


class Buffer:
    def __init__(self):
        self.text = ""

    def write(self, text):
        self.text += text

    def flush(self):
        pass


def put(text):
    data = text.encode()
    while data:
        data = data[os.write(1, data):]
