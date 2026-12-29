"""ScreenDriver attachment pastes and exact editor checks."""
import asyncio
import re

import prompts
from wire import Reject, require


# Quote *every* path: a leading slash opens command completion. Claude and
# Codex insert numbered chips. agy keeps pictures outside the text buffer.
PICTURES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
IMAGE = re.compile(r"\[Image #([1-9][0-9]*)\] *\Z")
MEDIA_DRAFT = re.compile(r"已附加 [1-9][0-9]* 个文件(?:\n|$)")


def media_draft(agent, mac):
    # This routes an aside even when the NEW message is text only. The
    # label alone never authorizes a key: verify the separate row below.
    return agent == "agy" and mac and MEDIA_DRAFT.match(mac["text"])


def plan(paths, text):
    for i, (path, kind) in enumerate(paths):
        require(path.isprintable() and '"' not in path and "\\" not in path)
        picture = kind in PICTURES
        gap = " " if not picture and (i + 1 < len(paths) or text) else ""
        yield f'"{path}"' + gap, picture
    if text:
        yield text, False


class Editor:
    """A look can be repeated. Only the next paste advances the count."""

    def __init__(self, agent, before=""):
        self.agent = agent
        self.visible = before
        self.proven = ""
        self.media = 0

    def expect(self, part, picture, *, gap=False, unpadded=None):
        self.prefix = self.visible
        self.part, self.picture, self.gap = part, picture, gap
        self.unpadded = unpadded
        self.serial = None
        if self.agent == "agy" and picture:
            self.media += 1

    def joined(self, view, addition):
        # A separating blank may first appear when the NEXT piece arrives.
        # Only vary the boundary, never blanks within paths or user text.
        # prompts.joined also checks a folded caption behind the full prefix.
        left = self.prefix.rstrip(" ")
        for prefix in dict.fromkeys((self.prefix, left, left + " " if left else "")):
            if prompts.joined(self.agent, view, prefix, addition):
                return prefix + addition

    def __call__(self, p, view):
        agent = p["kind"]
        require(agent == self.agent, "changed")
        addition = self.part
        if agent == "agy":
            require(prompts.agy_media(view) == self.media, "bottom")
            if self.picture:
                # There is no text chip. The rest of the field must still
                # be ours, including a previous quoted document if any.
                require(prompts.holds(agent, view, self.prefix) if self.prefix
                        else prompts.composer(agent, view) == "", "bottom")
                return
        elif self.picture:
            match = IMAGE.search(prompts.composer(agent, view) or "")
            require(match and match[0].strip() not in self.prefix
                    and self.serial in (None, match[1]), "bottom")
            addition = match[0]

        visible = self.joined(view, addition)
        if not visible and self.unpadded:
            visible = self.joined(view, self.unpadded)
        if not visible and self.gap:
            visible = self.joined(view, addition.removesuffix(" "))
        require(visible, "bottom")
        self.visible = visible
        self.proven = prompts.draft(agent, view)
        if self.picture:
            self.serial = match[1]

    async def override(self, action, p, pictures):
        # Apply send2's fresh-screen check to the representation the user
        # can actually see. A successful picture paste hides its path.
        action.before_paste, action.message = action.last_view, self.part
        if self.picture:
            action.check_editor = self
            await action.worker.io(action.no_prompt, p)
            action.message = (f"📎 {self.media} media attached" if self.agent == "agy"
                              else f"[Image #{self.serial}]")
        await action.sure_look(p, self.unpadded)
        if pictures:
            # Keep the count/chips through the final guard. A new caption
            # on its own could otherwise cover up a vanished attachment.
            seen = action.check_editor
            self(p, action.last_view)

            def check(current, view):
                seen(current, view)
                self(current, view)

            action.check_editor = check

    async def recover(self, action, p):
        # Never erase a changed draft, an unrecognised screen, a pre-existing
        # Mac draft joined to ours, or anything after a possible Return.
        if self.agent == "agy" or not action.text_issued:
            return

        def inspect(current, view):
            draft = prompts.draft(self.agent, view)
            require(draft, "draft")
            # The previous piece can remain unchanged, the image can have
            # stayed a literal path, or the last paste reply can be lost.
            if draft != self.proven and not (self.picture and self.joined(view, self.part)):
                self(current, view)
            action.last_draft = draft

        action.check_editor = inspect
        await action.worker.io(action.no_prompt, p)
        # As for aside, recheck identity and this exact draft before each key.
        await action.empty_editor(p, action.last_draft)


async def remove_media(action, p, expected):
    """agy KeyEscape clears its media list before ordinary Esc handling."""
    text = expected.partition("\n")[2]

    def match(current, view):
        action.match_draft(current, view, expected)
        require(prompts.agy_media(view) and prompts.composer("agy", view) == text, "draft")
        require(current["agent_status"] in ("idle", "done") and
                "esc to cancel" not in view.text.rstrip().splitlines()[-1], "draft")

    def inspect(current, view):
        action.last_draft = prompts.draft("agy", view)
        require(action.last_draft in (expected, text), "draft")
        if action.last_draft == text:
            require(prompts.agy_media(view) == 0, "draft")

    try:
        action.check_editor = match
        await action.guarded_write(p, "pane.send_keys", keys=["esc"])
        action.check_editor = inspect
        # Only one Escape. A second might cancel a turn or clear text.
        async with asyncio.timeout(2):
            while True:
                await asyncio.sleep(.06)
                await action.worker.io(action.no_prompt, p)
                if action.last_draft == text:
                    return text
    finally:
        action.check_editor = None


async def send(action, p, mark, text):
    from screen import paste

    action.check_recipient(p)
    agent = p["kind"]
    require(agent in ("claude", "codex", "agy"))
    store = action.worker.files
    keys = action.data.get("files")
    paths = await store.call(store.claim, keys, action.nonce) if keys else []
    message = action.message
    mac = action.data.get("mac")
    join = mac and mac["do"] == "join"
    editor = Editor(agent, mac["text"] if join else "")
    submitting = False
    try:
        sure = action.data.get("sure")
        parts = list(plan(paths, text))
        pictures = any(picture for _, picture in parts)
        if mac and mac["do"] == "aside":
            old = mac["text"]
            if media_draft(agent, mac):
                old = await remove_media(action, p, old)
            if old:
                await action.empty_editor(p, old)
        elif join:
            def match(current, view):
                action.match_draft(current, view, mac["text"])
                if agent == "agy":
                    require(prompts.agy_media(view) == 0, "draft")
            action.check_editor = match
            if agent == "agy":
                # agy consumes a trailing newline. Images occupy no editor
                # text, so keep each path alone and join the first text.
                for i, (part, picture) in enumerate(parts):
                    if not picture:
                        parts[i] = ("\n" + part, False)
                        break
            else:
                parts.insert(0, ("\n", False))
        for i, (part, picture) in enumerate(parts):
            unpadded = action.data["text"] if action.unpadded and i + 1 == len(parts) else None
            gap = i + 1 < len(parts) and part.endswith(" ")
            previous = getattr(action, "pasted_at", None)
            try:
                await action.guarded_write(p, "pane.send_text", text=paste(part))
            except Exception:
                # before_send ran but the reply may have been lost. A
                # fresh read can still identify this exact partial draft.
                if getattr(action, "pasted_at", None) != previous:
                    editor.expect(part, picture, gap=gap, unpadded=unpadded)
                raise
            editor.expect(part, picture, gap=gap, unpadded=unpadded)
            await asyncio.sleep(.3)
            if sure:
                await editor.override(action, p, pictures)
            else:
                action.check_editor = editor
        if action.data["mode"] == "submit":
            submitting = True
            await action.guarded_write(p, "pane.send_keys", keys=["enter"], mark=mark)
        elif not sure:
            await action.worker.io(action.no_prompt, p)
    except Exception as exc:
        if not join and (not submitting or isinstance(exc, Reject)):
            try:
                await editor.recover(action, p)
            except Exception:
                pass  # preserve the original failure and its unknown outcome
        raise
    finally:
        action.check_editor = None
        action.message = message
        if keys and not action.issued:
            # A draft, request or recipient change before the first write
            # is safe to correct and send again with a new action nonce.
            await store.call(store.release, action.nonce)
