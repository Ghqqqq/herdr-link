"""ScreenDriver observations, command provenance and guarded queue opening."""
import re
import secrets
import time
from contextlib import nullcontext
from dataclasses import dataclass

import arbiter
import engine
import herdr
import prompts
from screen import ScreenAction, turn
from wire import Reject, require


def command_binding(p):
    return herdr.identity(p), p.get("agent_name"), p.get("completion_seq")


def same_command(sent, now):
    # Herdr leaves the number out while a page counts as blocked.
    return sent[:2] == now[:2] and now[2] in (None, sent[2])


@dataclass
class Menu:
    state: str
    navigation: str | tuple
    appearance: str
    cut: bool = False
    own: bool = False  # prompts.own_page(): what stands there is proof enough

    def matches(self, stamp, navigation):
        return not self.cut and self.appearance == stamp[0] and self.navigation == navigation


class ScreenInbox:
    def command(self, p, text, made_at=0):
        """Only a submitted slash command proves who opened the next page.
        A key typed outside this worker, or a first look after a restart,
        has no such provenance and must not silence a request."""
        tid = p["terminal_id"]
        self.commands.pop(tid, None)
        self.turned.discard(tid)
        if self.menus.pop(tid, None):
            self.pages.pop(tid, None)
            self.changed.set()
        state = herdr.state(p)
        if state in ("working", "done", "idle") and re.fullmatch(r"/[\w:-]+(?: .*)?", text):
            self.commands[tid] = command_binding(p), state, text, time.monotonic(), made_at
            self.versions[tid] = object()  # discard any pre-Enter read
            self.request_screen(tid)

    def command_active(self, p):
        tid = p["terminal_id"]
        command = self.commands.get(tid)
        # Claude counts some commands as a turn of their own, with their page open.
        during = p["kind"] == "claude" and turn(p) and command and (command[1] == "working" or tid in self.turned)
        if (not during and p["agent_status"] not in ("idle", "done", "blocked")) or p.get("launch_pending"):
            return False
        shown = self.panes.get(tid)
        # Only the wait for the first panel expires. Loading and scrolling
        # can change an open page long after its command was submitted.
        return bool(command and same_command(command[0], command_binding(p))
                    and (not shown or same_command(command[0], command_binding(shown)))
                    and (tid in self.menus or time.monotonic() - command[3] <= 8))

    def below(self, p):
        """What the assistant does while a page covers it. Herdr may take the page for a question."""
        state = herdr.state(p)
        if state in ("working", "idle", "done"):
            return state
        known = self.states.get(p["terminal_id"], (None,))[0]
        return "working" if turn(p) else known if known in ("idle", "done") else "idle"

    def starting(self, tid):
        """A command that has just been sent and hasn't opened anything yet.
        Claude counts some as a short turn of their own."""
        command = self.commands.get(tid)
        return bool(command and tid not in self.menus and time.monotonic() - command[3] < 3)

    def page_token(self, tid, stamp, navigation):
        # The appearance is shared with passive observers. Only this
        # worker knows which command opened it.
        command = self.commands.get(tid)
        if command and navigation and not stamp[2] and tid in self.menus:
            return arbiter.digest((stamp[0], command[2], navigation))[:32]

    def unknown_panel(self, p, view):
        # Retain the same unrecognized page after revoking the command.
        # A changed view may be the return from transcript browsing.
        tid = p["terminal_id"]
        return bool(view and p["agent_status"] in ("idle", "done", "blocked")
                    and (tid in self.commands or tid in self.dialogs and self.previews.get(tid) == herdr.screen_lines(view))
                    and view.text.strip()
                    and prompts.draft(p["kind"], view) is None and not prompts.clear(p["kind"], view))

    def inspect_command(self, p, record=None, *, background=False):
        tid = p["terminal_id"]
        with nullcontext(record) if record else arbiter.record(tid, background=background) as locked:
            menu = self.menus.get(tid)
            before = locked.stamp()[0]
            cut = True
            try:
                dialog = herdr.inspect_dialog(p, record=locked, background=background, command=True)
                require(not menu or dialog[3].text.strip(), "bottom")
                cut = False
                return dialog
            finally:
                # Only Esc can follow our own unreadable frames back to the
                # same panel. A key or another appearance breaks the chain.
                if menu and menu.appearance == before and (cut or menu.cut):
                    menu.appearance, menu.cut = locked.stamp()[0], cut

    def screen_observe(self, p, parsed, pending, stamp, view=None):
        if not self.online:
            return
        tid = p["terminal_id"]
        if view:
            self.screen_engine(p, view)
        own = bool(view and not parsed and prompts.own_page(p["kind"], view) and prompts.navigation(p["kind"], None, view))
        if own and not p.get("launch_pending") and not self.command_active(p):
            # Nobody here knows who has opened it, or that is forgotten. It asks for nothing all the same.
            self.commands[tid] = command_binding(p), self.below(p), "", time.monotonic(), 0
            if turn(p):
                self.turned.add(tid)
        command = self.commands.get(tid)
        navigation = None
        if not pending and not parsed and self.unknown_panel(p, view):
            pending = True
        if command:
            _, state, text, at, _ = command
            during = p["kind"] == "claude" and turn(p) and view and prompts.claude_modal(view)
            if during and state != "working":
                self.turned.add(tid)
            if p["agent_status"] == "working" and not during and self.starting(tid):
                self.turned.add(tid)
                self.due[tid] = time.monotonic() + .2
            elif self.command_active(p) and (p["agent_status"] != "working" or during):
                # After a turn, however short, a list can be the assistant's
                # question. A page only ever takes Esc, and Claude's own
                # panel in place of the editor is never a question.
                if not (parsed and tid in self.turned) or during:
                    navigation = prompts.navigation(p["kind"], parsed, view, command=True)
                previous = self.menus.get(tid)
                if navigation and previous and not own and not previous.matches(stamp, navigation) and not any(
                        op.tid == tid and (op.follows_escape(p, parsed, stamp, view, navigation)
                                           or op.kind == "answer" and not op.page and op.issued)
                        for op in (self.worker.acting if self.worker else ())):
                    # A different panel appeared without a navigation key.
                    navigation = None
                if navigation:
                    pending = True
                    if not previous or not previous.matches(stamp, navigation):
                        self.menus[tid] = Menu(state, navigation, stamp[0], own=own)
                        self.changed.set()
                elif parsed or tid in self.menus:
                    self.commands.pop(tid, None)
                elif time.monotonic() - at < 2 and view and (
                        prompts.command_redraw(p["kind"], view) or prompts.draft(p["kind"], view) is None):
                    # Between Return and the page stand half-painted frames,
                    # some without an editor.
                    self.due[tid] = time.monotonic() + .12
                elif (pending or (view and view.text.strip())) and not (
                        view and prompts.command_echo(p["kind"], view, text)):
                    self.commands.pop(tid, None)
            else:
                self.commands.pop(tid, None)
            if not navigation and self.menus.pop(tid, None):
                self.changed.set()
        token = None if parsed else self.page_token(tid, stamp, navigation)
        page = (token, navigation) if token else None
        if self.pages.get(tid) != page:
            if page:
                self.pages[tid] = page
            else:
                self.pages.pop(tid, None)
            self.changed.set()
        preview = None
        if view and (pending or herdr.state(p) == "needs_you") and (
                not parsed or stamp[2] or getattr(parsed, "preview", False)):
            preview = herdr.page_lines(p["kind"], view) if own else herdr.screen_lines(view)
        if self.previews.get(tid) != preview:
            if preview is None:
                self.previews.pop(tid, None)
            else:
                self.previews[tid] = preview
            self.changed.set()
        browsed = bool(pending and not parsed and view and prompts.browsing(p["kind"], view))
        if pending != (tid in self.dialogs) or browsed != (tid in self.browsed):
            (self.browsed.add if browsed else self.browsed.discard)(tid)
            if pending:
                self.dialogs.add(tid)
            else:
                self.dialogs.discard(tid)
            # Timestamp the observation, not the next rate-limited publish.
            self.track(tid, self.state(p))
            self.changed.set()
        fp = parsed.prompt["fp"] if parsed else None
        previous = self.prompts.get(tid)
        if not parsed or stamp[2]:
            if previous:
                self.invalidate(tid, keep_dialog=pending)
            return
        same = previous and previous["fp"] == fp and self.appearances.get(tid) == stamp
        ident = previous["id"] if same else secrets.token_urlsafe(16)
        self.appearances[tid] = stamp
        self.parsed[tid] = parsed
        prompt = dict(parsed.prompt, id=ident, assurance="checked", waitID=arbiter.digest(stamp[0])[:24])
        if prompt != previous:
            self.prompts[tid] = prompt
            self.changed.set()

    def screen_engine(self, p, view):
        value = engine.screen(p["kind"], view)
        tid = p["terminal_id"]
        if tid in self.old_notices:
            # A verified mark or newer command can precede the matching
            # notice by several seconds. A covered screen says nothing.
            if value and any(engine.meets(old, value) for old in self.old_notices[tid]):
                return {}
            if value or (view and prompts.composer("claude", view) == ""):
                self.old_notices.pop(tid)
        self.note_engine(p, value)
        return value

    def screen_state(self, p):
        tid = p["terminal_id"]
        if tid in self.dialogs:
            if tid in self.menus:
                menu, state = self.menus[tid], herdr.state(p)
                # The turn below a page can end while it is open.
                return state if menu.state == "working" and state in ("idle", "done") else menu.state
            # What a command has begun to paint is not known to ask for anything yet.
            if tid not in self.browsed and not self.starting(tid):
                return "needs_you"
        if self.process_cache.get(tid, (0, False))[1]:
            return "stopped"
        state = herdr.state(p)
        if state == "needs_you" and tid in self.unread:
            # A status event alone doesn't tell us whether to offer buttons.
            return self.states.get(tid, ("working",))[0]
        return state

    def screen_turn(self, tid, p, state):
        followup = p["kind"] == "codex" and getattr(self.parsed.get(tid), "question", False)
        return "working" if state == "working" or (followup and herdr.state(p) == "working") else "idle"

    def screen_present(self, tid, card, state):
        if tid in self.menus:
            card["menu"] = True
        if tid in self.prompts:
            card["prompt"] = self.prompts[tid]
        if tid in self.previews and (state == "needs_you" or tid in self.menus):
            card["screen"] = self.previews[tid]
            if tid in self.menus and tid in self.pages:
                card["page"] = self.pages[tid][0]

    async def hold_question(self, p, parsed, stamp, view):
        # Use the normal pane samples for the three quiet seconds. No
        # terminal lock, extra polls or sleeping tasks during that time.
        tid = p["terminal_id"]
        frame, hidden = getattr(parsed, "queue_frame", ""), False
        if not parsed and p["kind"] == "codex" and prompts.has_queue(view):
            # Nobody can answer what stands above a small window. Herdr may
            # already count this one as blocked.
            frame = prompts.hidden_question(view)
            hidden = bool(frame) and p["agent_status"] == "blocked"
        if (not frame or stamp[2] or not (turn(p) or hidden) or not self.worker.phone
                or self.worker.writing(tid) or (p.get("scroll") or {}).get("offset_from_bottom")):
            self.folded.pop(tid, None)
            return
        sample = p.get("run"), stamp, frame
        previous, since = self.folded.get(tid, (None, 0))
        now = time.monotonic()
        if sample != previous:
            self.folded[tid] = sample, now
        elif now - since >= 3:
            self.folded[tid] = sample, float("inf")
            try:
                await ScreenAction.open_queue(self.worker, p, parsed, stamp, frame)
            except Exception:
                pass  # No retry or phone response. Keep observing the real screen.
            self.request_screen(tid)
        else:
            self.due[tid] = min(self.due[tid], since + 3)

    def background_turn(self, p, version):
        tid = p["terminal_id"]
        if (p["agent_status"] != "working" or p.get("launch_pending") or p.get("newborn") or p.get("focused")
                or (p.get("scroll") or {}).get("offset_from_bottom") or tid in self.unread
                or tid in self.launches or tid in self.commands or tid in self.menus
                or tid in self.dialogs or tid in self.pages or tid in self.prompts
                or tid in self.worker.engines.waiting or any(op.tid == tid for op in self.worker.acting)):
            return
        active = self.worker.feeds.active
        terminal = getattr(self.worker, "term", None)
        if active and active["id"] == tid or terminal and terminal.tid == tid:
            return
        session = self.sessions.panes.get(tid)
        if (session and session.background_turn and not session.moving() and not session.covered
                and session.backend.state == "working" and session.backend.turn == session.running
                and {"requests", "turn"} <= session.backend.can and not session.backend.requests
                and not getattr(session.backend, "terminal_request", False) and not session.plan()):
            return (version, session.background_turn, p.get("focused"),
                    p["rect"].get("width"), p["rect"].get("height"), herdr.viewport_rows(p))

    async def screen_check(self, p, version):
        tid = p["terminal_id"]
        try:
            inspect = self.inspect_command if self.command_active(p) else herdr.inspect_dialog
            options = dict(working=work) if (work := self.background_turn(p, version)) else {}
            parsed, pending, stamp, view = await self.worker.io(inspect, p, background=True, **options)
        except Exception as exc:
            if not self.online or version != self.versions.get(tid):
                return
            if isinstance(exc, herdr.ReadChanged):
                self.screen_health(tid, exc.field)
            busy = isinstance(exc, Reject) and str(exc) == "busy"
            if busy:
                self.due[tid] = time.monotonic() + .1
            if tid in self.unread and time.monotonic() >= self.unread[tid] and herdr.state(p) == "needs_you":
                # Don't hide a blocked pane indefinitely behind a broken read.
                del self.unread[tid]
                self.invalidate(tid)
                self.changed.set()
            elif not busy and tid not in self.unread:
                self.invalidate(tid, keep_dialog=True)
            return
        current = self.panes.get(tid)
        if (self.online and current and herdr.identity(current) == herdr.identity(p)
                and version == self.versions.get(tid)):
            if tid in self.unread:
                del self.unread[tid]
                self.changed.set()
            self.screen_health(tid)
            self.observe(current, parsed, pending, stamp, view)
            if self.first_timer and not self.unread:
                self.first_inbox()
            self.worker.feeds.live_view(current, view)
            if not self.sessions.for_pane(current).owns():
                await self.hold_question(current, parsed, stamp, view)
