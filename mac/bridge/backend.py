"""What a backend of an assistant looks like to the bridge. Shared by all of them, no logic of its own.

A Provider serves all panes of one assistant. It gets the panes as Targets and keeps
one Backend for each pane whose conversation it knows for certain."""
from collections.abc import Callable, Mapping
import contextvars
from dataclasses import dataclass, field
from typing import Any, Protocol

ABILITIES = frozenset(("requests", "turn", "send", "files", "answer", "stop", "engine", "queue"))


# The driver sets this for one operation. A provider calls it in the task of the
# operation as the very last step before the bytes of a write leave. It raises
# Reject when the action has lost its permission: the phone is gone, or it is too old.
before_write = contextvars.ContextVar("before_write", default=None)


class Uncertain(Exception):
    """It was written, and nobody knows if it arrived. It is never written again."""


@dataclass(frozen=True)
class Target:
    """A pane as Herdr shows it. `session_id` only if Herdr or the arguments name it."""
    terminal_id: str
    pane_id: str
    kind: str
    agent_name: str | None = None
    cwd: str = ""
    title: str = ""
    session_id: str | None = None
    pid: int | None = None
    group: int | None = None
    argv: tuple[str, ...] = ()
    started_at: float | None = None  # seconds since 1970
    # Herdr's word for it: working, blocked, done, idle or "". It changes all the time
    # and says nothing about who this is, so it takes no part in comparisons.
    agent_status: str = field(default="", compare=False)
    health: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Option:
    id: str
    label: str
    role: str = "neutral"  # accept, accept_more, reject, neutral
    hint: str = ""


@dataclass(frozen=True)
class Question:
    id: str
    title: str
    options: tuple[Option, ...] = ()
    detail: str = ""
    header: str = ""
    multi: bool = False
    free_text: bool = False
    # As docs/protocol-v2.md has them in Prompt. `detail` is the command or the path
    # alone, never the raw arguments of a tool.
    note: str = ""     # what the assistant says about it, its description or its reason
    warning: str = ""  # a warning about this request, always shown
    diff: str = ""     # unified diff, when it is known


@dataclass(frozen=True)
class Request:
    """Everything that waits for a person. An approval or a plan has one question."""
    id: str
    kind: str  # approval, choice, plan
    questions: tuple[Question, ...]
    turn: str | None = None
    cwd: str = ""
    subagent: str = ""
    at: float | None = None
    optional: bool = False  # the assistant goes on meanwhile, nothing else is locked
    raw: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Answer:
    question_id: str
    options: tuple[str, ...] = ()
    text: str = ""


@dataclass(frozen=True)
class Queued:
    id: str
    text: str
    nonce: str | None = None


class Backend(Protocol):
    target: Target
    conversation: str           # the assistant's own id of it
    can: frozenset[str]         # of ABILITIES, right now. Empty: use the screen for everything
    # Optional: what is missing there now and comes back by itself within seconds. Sends
    # are brought to it all the same, and its send() waits, before it writes anything.
    soon: frozenset[str]
    state: str                  # idle, working, needs_you
    turn: str | None
    requests: Mapping[str, Request]
    queued: tuple[Queued, ...]
    # nonce -> the assistant's own id of that message, as its record has it. Only the
    # last ones, and only where the assistant says it. Empty is allowed.
    echoes: Mapping[str, str]
    # Optional: nonces of messages it had only queued and has thrown away unread, when
    # somebody stopped the turn. Newest last, at most 64, only with proof.
    dropped: tuple[str, ...]

    # Each returns when the assistant has confirmed it. Otherwise: wire.Reject(code) if
    # nothing was written, Uncertain if something was. One exception: if the assistant's
    # own record shows that the request was settled in another way (somebody else was
    # faster, or it understood the answer differently), that is known and final, and
    # it is Reject("prompt_changed").
    async def send(self, text: str, files: tuple[str, ...], nonce: str) -> None: ...
    async def answer(self, request_id: str, answers: tuple[Answer, ...]) -> None: ...
    async def stop(self, turn: str) -> None: ...
    async def set_engine(self, model: str | None, effort: str | None) -> None: ...


class Provider(Protocol):
    """async with Provider(changed): …   `changed(terminal_id)` is called on the loop after
    every change of a backend, also when it comes or goes."""
    backends: Mapping[str, Backend]  # by terminal_id, only those that are attached
    # terminal_id -> why it is not attached although it could be, a few words without any
    # private data, for example "version 0.181.0". Empty is allowed.
    unavailable: Mapping[str, str]

    def __init__(self, changed: Callable[[str], None]) -> None: ...
    async def __aenter__(self) -> "Provider": ...
    async def __aexit__(self, *exc) -> None: ...
    def update(self, targets: Mapping[str, Target]) -> None: ...
