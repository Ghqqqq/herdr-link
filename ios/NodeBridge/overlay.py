"""Let upstream Darwin netmon use its portable monitor if route sockets are denied."""
import shutil
import os
from pathlib import Path

out = Path(os.environ["NODE_BUILD"])
module = Path(os.environ["GOMODCACHE"]) / "tailscale.com@v1.106.7"
local = out / "tailscale.com"
if not local.exists():
    shutil.copytree(module, local)
source = module / "net/netmon"
route, poll = source / "netmon_darwin.go", source / "polling.go"
needle = "fd, err := unix.Socket(unix.AF_ROUTE, unix.SOCK_RAW, 0)"
assert route.read_text().count(needle) == 1
(out / route.name).write_text(route.read_text().replace("logf logger.Logf, _ *Monitor", "logf logger.Logf, m *Monitor").replace(
    needle, needle + """
    if err == unix.EPERM || err == unix.EACCES {
        return newPollingMon(logf, m)
    }"""))
(out / poll.name).write_text(poll.read_text().replace("//go:build !windows && !darwin", "//go:build !windows"))
for p in (route, poll):
    target = local / "net/netmon" / p.name
    target.chmod(0o644)
    target.write_text((out / p.name).read_text())
(out / "lab.mod").write_text(Path("go.mod").read_text() + f'\nreplace tailscale.com => "{local}"\n')
(out / "lab.sum").write_text(Path("go.sum").read_text())
