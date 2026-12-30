"""Input decoder: keys, mouse, focus and paste from the bytes of a terminal.

A sequence that has started is never read as keys, however it is split. What is
unknown, damaged or cut off is dropped as a whole.
"""
import codecs
import re
import time

ALONE = .015        # an Escape that nothing follows for this long was the key
RESCUE = .5         # inside a paste: silence around an Escape that the user has pressed
STUCK = 2           # a paste that has been silent for this long is mentioned
CLICK = .1          # a click arrives within this time, or it is dropped
LIMIT = 256

NAMES = {"\r": "enter", "\n": "enter", "\x7f": "back", "\b": "back", "\t": "tab", "\x15": "clearline", "\x03": "esc"}
# What a text field needs besides. Only told while one is open, see Decoder.fields.
EDITS = {"\x01": "home", "\x05": "end", "\n": "newline", "\x0f": "ctrl-o", "\x17": "wordback"}
KEYS = {9: "tab", 13: "enter", 27: "esc", 127: "back"}
ARROWS = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
MOUSE = re.compile(r"<(\d{1,4});(\d{1,5});(\d{1,5})")
END = b"\x1b[201~"


class Decoder:
    """view: which frame is on the screen, None while that is changing. A click carries the frame of its first byte."""

    def __init__(self, clock=None, view=None):
        self.clock = clock or time.monotonic
        self.view = view or (lambda: 0)
        self.state = "keys"     # keys, escape, control, letter, text, close, skip, paste
        self.args = bytearray()
        self.tail = b""         # the last bytes of a paste that could begin its end mark
        self.pasted = bytearray()
        self.skip = 0
        self.utf = codecs.getincrementaldecoder("utf-8")("ignore")
        self.heard = float("-inf")
        self.left = None        # when an Escape was given out because nothing followed. Any byte clears it
        self.began = (float("-inf"), None)      # when the current sequence began, and on which frame
        self.rescue = False     # an Escape of its own inside a paste
        self.told = False       # that this paste does not end
        self.fields = False     # a text field is open: more keys mean something
        self.older = 0          # how many of the last events began in an earlier read. None: it still goes on

    @property
    def pending(self):
        """Whether time alone will decide something."""
        return self.state in ("escape", "close") or self.state == "paste" and (self.rescue or not self.told)

    @property
    def deadline(self):
        return self.heard+(ALONE if self.state in ("escape", "close") else RESCUE if self.rescue else STUCK)

    def expire(self):
        if not self.pending or self.clock() < self.deadline:
            return []
        if self.state == "paste" and not self.rescue:
            self.told = True
            return [("stuck", None)]
        self.left = self.clock()
        if self.state == "close":
            # An Escape gets us out of a cut-off reply. It may still be half of its end mark.
            self.state = "keys"
            return []
        broken = self.state == "paste"      # what it still sends will look like keys
        self.end_paste()
        return [("broken", None)]*broken+[("key", "esc")]

    def end_paste(self):
        self.state, self.tail, self.rescue, self.told = "keys", b"", False, False
        self.pasted.clear()

    def feed(self, raw, paste_limit=LIMIT):
        now = self.clock()
        out, older = [], None if self.state != "keys" else 0
        if self.state == "paste":
            # Only its end mark ends a paste, or an Escape that stands alone in time. What it held is dropped.
            self.rescue = raw == b"\x1b" and (now-self.heard >= RESCUE or self.rescue)
            self.told = False
        elif self.state == "keys" and self.left is not None:
            # The rest of a sequence whose Escape was already given out. These characters mean nothing else
            # here, however late they come. A lone P, O or X after a pause can also be a key.
            since = now-self.left
            if raw[:1] == b"\\":          # the end of a terminal reply split after its Escape
                self.state = "close"
            elif raw[:1] in (b"[", b"]", b"_", b"^") or raw[:1] == b"P" and (since < .1 or len(raw) > 1) \
                    or since < .1 and raw[:1] in (b"O", b"X") \
                    or since < 1 and re.match(rb"O[A-DFHP-S]", raw):
                self.state = "escape"
        self.left = None
        self.heard = now
        i = 0
        while i < len(raw):
            if self.state == "paste":
                i = self.paste(raw, i, out, paste_limit)
            else:
                self.byte(raw[i], out)
                i += 1
            if older is None and self.state == "keys":
                older = len(out)
        self.older = older
        return out

    def paste(self, raw, i, out, limit):
        data = self.tail+raw[i:]
        end = data.find(END)
        room = max(0, limit*4-len(self.pasted))
        if end < 0:
            keep = next((n for n in range(len(END)-1, 0, -1) if data.endswith(END[:n])), 0)
            self.pasted += data[:min(len(data)-keep, room)]
            self.tail = data[len(data)-keep:]
            return len(raw)
        self.pasted += data[:min(end, room)]
        out.append(("paste", self.pasted.decode("utf-8", "ignore")[:limit]))
        i += end+len(END)-len(self.tail)
        self.end_paste()
        return i

    def byte(self, b, out):
        c = chr(b)
        if self.state == "skip":            # the three bytes of an old mouse report
            self.skip -= 1
            if not self.skip:
                self.state = "keys"
        elif self.state == "text":          # an answer or a title from the terminal, up to its end
            if b == 7:
                self.state = "keys"
            elif b == 27:
                self.state = "close"
        elif self.state == "close":
            self.state = "keys" if c == "\\" else "escape"
            if self.state == "escape":      # cut off by the next sequence
                self.byte(b, out)
        elif b == 27:
            if self.state == "escape":
                out.append(("key", "esc"))
            self.utf.reset()
            self.state = "escape"
            self.began = self.clock(), self.view()
        elif self.state == "escape":
            if c == "[":
                self.args.clear()
                self.state = "control"
            elif c == "O":
                self.state = "letter"
            elif c in "]P_^X":
                self.state = "text"
            else:                           # Alt with a key does nothing, but the key was touched
                self.state = "keys"
                out.append(("alt", NAMES.get(c, c)))
        elif self.state == "letter":
            self.state = "keys"
            if c in ARROWS:
                out.append(("key", ARROWS[c]))
        elif self.state == "control":
            if 0x20 <= b < 0x40:
                if len(self.args) < 64:
                    self.args.append(b)
            else:
                self.state = "keys"
                if 0x40 <= b < 0x7f:
                    self.control(self.args.decode("ascii"), c, out)
        elif b < 0x80:
            self.utf.reset()
            if self.fields and c in EDITS:
                out.append(("key", EDITS[c]))
            elif c in NAMES or b >= 0x20:
                out.append(("key", NAMES.get(c, c)))
        else:
            text = self.utf.decode(bytes([b]))
            if text:
                out.append(("key", text))

    def told_apart(self, code, held, out):
        """A key that a terminal reports together with what is held: Return with Shift is not Return."""
        mods = held-1
        if mods & 56:
            if self.fields and code == 127 and mods & 63 == 8:
                out.append(("key", "clearline"))
            return
        shift, alt, ctrl = (bool(mods & bit) for bit in (1, 2, 4))
        if not self.fields:
            if code == 27 or code == 99 and ctrl and not alt:
                out.append(("key", "esc"))
            return
        name = KEYS.get(code)
        if name:
            if shift or alt or ctrl:
                name = {"enter": "newline", "tab": "backtab", "back": "wordback" if alt or ctrl else "back"}.get(name, name)
            out.append(("key", name))
        elif ctrl and not alt and 97 <= code <= 122:
            c = chr(code-96)
            if c in EDITS or c in NAMES:
                out.append(("key", EDITS.get(c) or NAMES[c]))
        elif alt and not ctrl and 32 <= code < 127:
            out.append(("alt", chr(code)))
        elif not alt and not ctrl and 32 <= code < 0x110000 and chr(code).isprintable():
            out.append(("key", chr(code).upper() if shift else chr(code)))

    def control(self, args, final, out):
        if final == "~":
            if args == "200":
                self.end_paste()
                self.state = "paste"
            elif args in ("5", "6"):
                out.append(("key", "pageup" if args == "5" else "pagedown"))
            elif args in ("1", "4", "7", "8"):
                out.append(("key", "home" if args in ("1", "7") else "end"))
            elif found := re.fullmatch(r"27;(\d{1,3});(\d{1,7})", args):
                self.told_apart(int(found[2]), int(found[1]), out)
        elif final == "u":
            if found := re.fullmatch(r"(\d{1,7})(?::\d*)*(?:;(\d{1,3})(?::[12])?)?", args):
                self.told_apart(int(found[1]), int(found[2] or 1), out)
        elif final == "Z" and self.fields:
            out.append(("key", "backtab"))
        elif final in "Mm":
            found = MOUSE.fullmatch(args)
            at, frame = self.began
            if found and final == "M":
                if self.clock()-at <= CLICK:
                    out.append(("mouse", (int(found[1]), int(found[2])-1, int(found[3])-1, frame)))
            elif not args and final == "M":
                self.state, self.skip = "skip", 3
        elif final in "IO" and not args:
            out.append(("focus", final == "I"))
        elif final in ARROWS and (found := re.fullmatch(r"(?:1;(\d{1,3}))?", args)):
            if not (found[1] and (int(found[1])-1) & 56):
                out.append(("key", ARROWS[final]))
