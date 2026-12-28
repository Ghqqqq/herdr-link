"""One Mac home launch. Keep the newborn lock after the one-shot command exits."""
import asyncio
from contextlib import AsyncExitStack
from functools import partial
import json
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from actions import Action
from engine import choice
from engines import Engines
from herdr import ApiError
from wire import Reject, action, require


class DeskWorker:
    """Only the I/O and arbiter context. No phone connection or second ledger."""
    serial = 0
    inbox = None

    def __init__(self):
        self.stop = asyncio.Event()
        self.locks = {}
        self.engines = Engines(self)

    def lock(self, kind, key):
        return self.locks.setdefault((kind, key), asyncio.Lock())

    def io(self, operation, *args, **kwargs):
        return asyncio.get_running_loop().run_in_executor(None, partial(operation, *args, **kwargs))


async def launch(request):
    kind, opts = request["kind"], request["options"]
    require(kind != "shell" and opts.keys() <= {"cwd", "label", "focus", "workspace_id"}
            and opts.get("focus") is True and Path(opts["cwd"]).is_absolute())
    data = action(dict(type="launch", kind=kind, nonce=secrets.token_hex(16), access=request["access"],
                       **choice(request)))
    op = Action(DeskWorker(), data)
    async with AsyncExitStack() as activity:
        await op.launch(activity, desktop=opts)
        await op.start_agent()
        print(json.dumps(dict(pane_id=op.pid)), flush=True)
        if op.scope:
            await op.watch_start(activity.pop_all())


if __name__ == "__main__":
    try:
        asyncio.run(launch(json.loads(sys.stdin.buffer.readline(16384))))
    except (ApiError, Reject) as exc:
        print(json.dumps(dict(error="shell_timeout" if str(exc) == "busy" else str(exc))), flush=True)
