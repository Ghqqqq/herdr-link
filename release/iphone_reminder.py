"""Share the last confirmed expiry with the Mac menu and the home."""
from datetime import datetime
import json
from pathlib import Path
import tempfile


def latest(out):
    return max(out.glob("*/installed"), key=lambda p: p.stat().st_mtime_ns, default=None)


def summary(expiry):
    return json.dumps({"expiry": int(expiry.timestamp()) if expiry else None})


def remember(home, out):
    try:
        receipt = latest(out)
        if not receipt:
            return
        state = home / ".config/herdr/desk-state"
        saved = state / "iphone-signature.json"
        # A Mac update can come from an older checkout than the last phone install.
        if saved.exists() and saved.stat().st_mtime_ns > receipt.stat().st_mtime_ns:
            return
        expiry = datetime.fromisoformat(json.loads(receipt.read_bytes())["expiry"])
        if not expiry.tzinfo:
            return
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=state) as temp:
            note = Path(temp) / saved.name
            note.write_text(summary(expiry) + "\n")
            note.replace(saved)
            launcher = Path(temp) / "renew-iphone.command"
            launcher.symlink_to(Path(__file__).resolve().with_name(launcher.name))
            launcher.replace(state / launcher.name)
    except (OSError, ValueError, OverflowError, TypeError, KeyError, RecursionError):
        pass  # An optional reminder cannot change the outcome of a verified install.
