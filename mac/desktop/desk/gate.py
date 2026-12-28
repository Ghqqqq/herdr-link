"""The one place that decides whether a key or a click may decide something.

A decision is an answer to a request, or the last step before something starts
or changes. It counts only for the frame that the user really had in view.
"""

STAND = .35     # seconds that a frame has been in view, unchanged, before it can be answered
LIFT = .6       # seconds without a deciding key before the next one counts. A held key never pauses that long
WIDE = .9       # the same before the second click that grants a wider permission
STILL = .1      # seconds without any input, once nothing was waiting to be read


class Gate:
    def __init__(self):
        self.mark = None        # what the frame in view asks and where, down to the chosen option
        self.since = None       # when its last byte was out
        self.pressed = float("-inf")
        self.lift = LIFT
        self.empty = None       # since when nothing waits to be read, with this frame in view

    def painted(self, mark, visible, now):
        """A frame has reached the terminal completely, at this moment."""
        if mark is None or not visible:
            self.close()
        elif mark != self.mark or self.since is None:
            self.mark, self.since = mark, now
            self.empty = None   # what is waiting now was typed for the frame before

    def hush(self, now):
        """Nothing is waiting to be read."""
        if self.empty is None:
            self.empty = now

    def calm(self, now):
        """Whether input that arrives now was typed for this frame."""
        return self.empty is not None and now-self.empty >= STILL

    def close(self):
        """Something moved. Only the next frame in view opens the gate again."""
        self.mark = self.since = None

    def press(self, now, alone=True):
        """Note a deciding key. Returns how long no such key came before it, 0 if something came with it."""
        quiet = now-self.pressed if alone else 0
        self.pressed = now
        return quiet

    def open(self, mark, now, quiet, wide=False):
        """mark: what the current data ask, which must be what the frame showed."""
        return (mark is not None and mark == self.mark and self.since is not None and now-self.since >= STAND
                and quiet >= (max(WIDE, self.lift) if wide else self.lift))
