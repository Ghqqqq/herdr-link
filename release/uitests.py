"""Runs the screen tests of the iPhone app on several simulators at once.

    python3 release/uitests.py [--build] [--smoke] [--on 17,duo] [--lanes 17=2,duo=3] [--off] [--spare name,...] [Class | Class/test ...]

Every device kind gets lanes, each lane its own simulator. The tests are dealt
out by the time they took before, so the lanes end together. Tests that measure
time run afterwards, on a quiet Mac. A reported failure runs once more, alone: passing
then makes it "only passed alone", which is reported and still ends with 1, a
second failure "failed". A missing test, lost lane or unexplained nonzero exit
also ends with 1. Without names: every class in USUAL.
Simulators start one after another, each only when the Mac is calm: five at once
drove its load to 800. One that another run uses is left alone. They stay on for
the next run; --off shuts those down that this run started.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package import digest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IOS, LAB = os.path.join(HERE, "ios"), os.path.join(HERE, ".lab", "tmp")
TIMES = os.path.join(LAB, "uitest-times.json")
# Not in Documents, neither the build nor the source it is made from. The runner in the simulator
# opens files of both (the fonts of a test page, the object files to name the line of a failure),
# and macOS stops it there until somebody allows it on the screen. At night nobody does.
# The copy also means that the source can be worked on while the tests run.
CACHE = os.path.expanduser("~/Library/Caches/herdr-link")
BUILT, TREE = (os.path.join(CACHE, k+os.path.basename(HERE)) for k in ("ui-", "tree-"))
KINDS = {"17": ("iPhone-17", "iPhone-17-Pro"), "duo": ("iPhone-Duo",)}
FIRST = {"17": "HL-Foundation-17", "duo": "HL-Foundation-Duo"}      # these run what must run alone
SMOKE = ("InboxUITests/testPairingExplainsARefusalAndGoesOnByItself", "MacsUITests/testAddingNamingAndForgetting")
USUAL = ("InboxUITests", "AccessUITests", "CloseUITests", "ClearCrewUITests", "ShellUITests", "Shell2UITests", "Shell3UITests",
         "WalkUITests", "WebUITests", "MacsUITests", "AwakeUITests", "PictureUITests", "AskUITests", "DailyUITests",
         "DrawerUITests", "EngineUITests", "FileUITests", "HistoryUITests", "SettingsUITests", "TalkUITests", "TermUITests",
         "RealDayUITests", "PolishUITests", "TaskUITests", "AfterTurnUITests", "ReadUITests", "PlanUITests", "TalkLook")
ALONE = ("WalkUITests/", "WebUITests/testHowLongItTakes", "InboxUITests/testAnsweredCardWaitsForTheFinger", "InboxUITests/testShortOutageMovesNothing")
DONE = re.compile(r"Test Case '-\[\w+\.(\w+) (\w+)\]' (passed|failed|skipped) \(([\d.]+)")
WRONG = re.compile(r"error: -\[\w+\.(\w+) (\w+)\] : (.*)")


LIVE = []


def stop(*_):
    """Ends the lanes with everything they started, then this run."""
    for p in LIVE:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGTERM)
    os._exit(130)


def tests():
    found, folder = [], os.path.join(IOS, "UITests")
    for name in sorted(os.listdir(folder)):
        if name.endswith(".swift"):
            now = None
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                lines = f.readlines()
            for line in lines:
                m = re.match(r"\s*(?:final |@MainActor )*(?:class|extension)\s+(\w+)", line)
                now = m[1] if m else now
                m = re.match(r"\s*(?:@MainActor )?func (test\w+)\(", line)
                if m and now:
                    found.append(f"{now}/{m[1]}")
    return found


def simulators(kind):
    """Booted ones first. The one for tests that must run alone leads."""
    got = json.loads(subprocess.run(["xcrun", "simctl", "list", "devices", "available", "-j"], capture_output=True, text=True, check=True).stdout)
    newest = max((r for r in got["devices"] if "iOS" in r and got["devices"][r]), key=lambda r: [int(n) for n in re.findall(r"\d+", r)])
    fit = [d for d in got["devices"][newest] if d["name"].startswith("HL-") and d["deviceTypeIdentifier"].rsplit(".", 1)[1] in KINDS[kind]]
    return sorted(fit, key=lambda d: (d["name"] != FIRST[kind], d["state"] != "Booted", d["name"]))


def taken():
    """Simulators some other xcodebuild is testing on."""
    said = subprocess.run(["ps", "-Ao", "args"], capture_output=True, text=True).stdout
    return set(re.findall(r"xcodebuild .*?id=([0-9A-F-]{36})", said))


def calm(limit, patience=120):
    """Waits until the Mac has room. False if it never had."""
    end = time.time()+patience
    while running() > limit:
        if time.time() > end:
            return False
        time.sleep(2)
    return True


def running():
    """How many cores are busy now. The load average lags a minute behind."""
    said = subprocess.run(["ps", "-Ao", "pcpu"], capture_output=True, text=True).stdout.split()[1:]
    return sum(map(float, said))/100


def deal(todo, lanes, cost):
    """The longest first, each to the lane with the least to do."""
    piles = [[] for _ in range(lanes)]
    for t in sorted(todo, key=cost, reverse=True):
        min(piles, key=lambda p: sum(map(cost, p))).append(t)
    return [p for p in piles if p]


def run(folder, name, sim, todo, plan):
    """One lane. Return only the tests that reported."""
    # A run that was stopped leaves its settings behind, and the next one trips over them.
    subprocess.run(["xcrun", "simctl", "uninstall", sim["udid"], "local.herdr.handheld"], capture_output=True)
    log = os.path.join(folder, name+".log")
    call = ["nice", "-n", "5", "/usr/bin/xcodebuild", "test-without-building", "-xctestrun", plan, "-destination", f"platform=iOS Simulator,id={sim['udid']}",
            "-derivedDataPath", os.path.join(folder, name), "-parallel-testing-enabled", "NO"]+[f"-only-testing:HerdrLinkUITests/{t}" for t in todo]
    with open(log, "w") as f:
        lane = subprocess.Popen(call, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        LIVE.append(lane)
        # Apple's test service can stop for good in the middle of a test, with app and
        # runner idle. A lane that says nothing for five minutes is ended.
        while lane.poll() is None:
            time.sleep(2)
            if time.time()-os.path.getmtime(log) > 300:
                os.killpg(lane.pid, signal.SIGTERM)
                try:
                    lane.wait(20)
                except subprocess.TimeoutExpired:
                    os.killpg(lane.pid, signal.SIGKILL)
                    lane.wait()
    with open(log, encoding="utf-8", errors="replace") as f:
        text = f.read()
    why = {}
    for a, b, said in WRONG.findall(text):
        why.setdefault(f"{a}/{b}", said[:220])
    ended = {}
    for a, b, how, s in DONE.findall(text):
        test = f"{a}/{b}"
        if test not in ended or how == "failed":
            ended[test] = (how, float(s), why.get(test, ""))
    return ended, lane.returncode


def fingerprint(root):
    root = Path(root)
    parts = ["ios/project.yml", "ios/Source", "ios/Vendor", "ios/Resources", "ios/Tests", "ios/UITests", "ios/NodeBridge", "assets"]
    if (root / "ios/_build/Node").is_dir():
        parts.append("ios/_build/Node")
    return hashlib.sha256("".join(digest(root / part) for part in parts).encode()).hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--build", action="store_true")
    p.add_argument("--smoke", action="store_true", help="pairing and adding a Mac on Duo")
    p.add_argument("--on")
    p.add_argument("--lanes", default="17=2,duo=3")
    p.add_argument("--off", action="store_true")
    p.add_argument("--spare", default="", help="names of simulators to leave alone, with commas")
    p.add_argument("names", nargs="*")
    a = p.parse_args()
    if a.smoke:
        if a.names or a.on not in (None, "duo"):
            p.error("--smoke runs its own two tests on Duo")
        a.on, a.names = "duo", SMOKE
    a.on = a.on or "17,duo"
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    began = time.time()
    folder = os.path.join(LAB, "uitests", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(folder)
    receipt = Path(BUILT) / "screen-build.json"
    stale = "Screen test build missing or out of date. Run again with --build."
    if a.build:
        receipt.unlink(missing_ok=True)
        os.makedirs(TREE, exist_ok=True)
        subprocess.run(["rsync", "-ac", "--delete", "--delete-excluded", "--exclude", "_build", "--exclude", "*.xcodeproj",
                        IOS, os.path.join(HERE, "assets"), TREE], check=True)
        source = os.path.join(TREE, "ios")
        node = os.path.join(IOS, "_build", "Node")          # the built-in connection, as in the app that is delivered
        if os.path.isdir(node):
            os.makedirs(os.path.join(source, "_build"), exist_ok=True)
            subprocess.run(["rsync", "-ac", "--delete", node, os.path.join(source, "_build")], check=True)
        copied = fingerprint(TREE)
        subprocess.run(["xcodegen", "generate", "--quiet"], cwd=source, stdin=subprocess.DEVNULL, check=True)
        with open(os.path.join(folder, "build.log"), "w") as f:
            code = subprocess.run(["nice", "-n", "5", "/usr/bin/xcodebuild", "build-for-testing", "-project", "HerdrLink.xcodeproj", "-scheme", "HerdrLink",
                                   "-configuration", "Debug", "-destination", "generic/platform=iOS Simulator", "-derivedDataPath", BUILT,
                                   "CODE_SIGNING_ALLOWED=NO", "ARCHS=arm64"], cwd=source, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
        if code:
            sys.exit("The build failed, see "+f.name)
        print(f"built in {time.time()-began:.0f} s", flush=True)
    products = Path(BUILT) / "Build/Products"
    plan = max(products.glob("*.xctestrun"), key=os.path.getmtime, default=None)
    if plan is None:
        sys.exit(stale)
    stamp = dict(source=fingerprint(HERE), plan=plan.name, digest=digest(plan))
    if a.build:
        if stamp["source"] != copied:
            sys.exit(stale)
        receipt.write_text(json.dumps(stamp))
    else:
        try:
            if json.loads(receipt.read_bytes()) != stamp:
                sys.exit(stale)
        except (ValueError, OSError):
            sys.exit(stale)

    every, wanted = tests(), a.names or USUAL
    unknown = [n for n in wanted if not any(t == n or t.startswith(n+"/") for t in every)]
    if unknown:
        sys.exit("No such test: "+", ".join(unknown))
    todo = [t for t in every if any(t == n or t.startswith(n+"/") for n in wanted)]
    times = {}
    if os.path.exists(TIMES):
        with open(TIMES) as f:
            times = json.load(f)
    lanes = {k: int(n) for k, n in (part.split("=") for part in a.lanes.split(","))}
    kinds, errors = a.on.split(","), []
    results, sims, booted, busy = {k: {} for k in kinds}, {}, [], taken()

    def together(jobs):
        if not jobs:
            return
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            lanes = [pool.submit(run, folder, *job, plan) for kind, *job in jobs]
            for (kind, name, _, expected), lane in zip(jobs, lanes):
                try:
                    ended, code = lane.result()
                except (Exception, SystemExit) as e:
                    errors.append(f"{name} crashed: {e!r}")
                    ended, code = {}, None
                # xcodebuild exits with 65 for an ordinary test failure.
                if code and not (code == 65 and any(t in ended and ended[t][0] == "failed" for t in expected)):
                    errors.append(f"{name}: xcodebuild exited with {code}, see {name}.log")
                for t in expected:
                    if t not in ended:
                        errors.append(f"{name}: {t} never reported, see {name}.log")
                    results[kind][t] = ended.get(t, ("missing", 0, "It never reported"))

    jobs = []
    for k in kinds:
        cost = lambda t: times.get(k, {}).get(t, 18)+3
        sims[k] = [d for d in simulators(k) if d["udid"] not in busy and d["name"] not in a.spare.split(",")][:max(1, lanes.get(k, 1))]
        if not sims[k]:
            sys.exit(f"No free simulator for {k}")
        free = [t for t in todo if not t.startswith(ALONE)]
        for n, pile in enumerate(deal(free, len(sims[k]), cost)):
            jobs.append((k, f"{k}-{n+1}", sims[k][n], pile))
    for s in [s for k in kinds for s in sims[k] if s["state"] != "Booted"]:
        if not calm(os.cpu_count()*.6):
            sys.exit("The Mac is too busy for more simulators. Nothing was tested.")
        subprocess.run(["nice", "-n", "10", "xcrun", "simctl", "bootstatus", s["udid"], "-b"], capture_output=True)
        booted.append(s["udid"])
    if booted:
        calm(os.cpu_count()*.6)
        print(f"{len(booted)} simulators started, {time.time()-began:.0f} s", flush=True)
    print(f"{len(todo)} tests on {' and '.join(kinds)}, {len(jobs)} at a time", flush=True)
    together(jobs)
    print(f"the lanes are through after {time.time()-began:.0f} s", flush=True)
    shaky, broken = [], []
    for k in kinds:
        quiet = [t for t in todo if t.startswith(ALONE)]
        if quiet:
            calm(os.cpu_count()*.4)
            together([(k, f"{k}-alone", sims[k][0], quiet)])
        again = [t for t, r in results[k].items() if r[0] == "failed"]
        before = {t: results[k][t] for t in again}
        if again:
            together([(k, f"{k}-again", sims[k][0], again)])
        for t in again:
            (shaky if results[k][t][0] == "passed" else broken).append((k, t, before[t][2] if results[k][t][0] == "passed" else results[k][t][2]))
        for t, (how, took, _) in results[k].items():
            if how == "passed":
                times.setdefault(k, {})[t] = round(took, 1)
    with open(TIMES, "w") as f:
        json.dump(times, f, indent=1, sort_keys=True)

    for k in kinds:
        for t in todo:
            if t not in results[k]:
                errors.append(f"{k}: {t} never reported")
        n = [r[0] for r in results[k].values()]
        print(f"{k}: {n.count('passed')} passed, {n.count('skipped')} skipped, {n.count('failed')} failed, {n.count('missing')} missing")
    for error in errors:
        print(f"error: {error}")
    for title, rows in (("only passed alone", shaky), ("failed", broken)):
        for k, t, said in rows:
            print(f"{title}: {k} {t}: {said}")
    if a.off:
        for udid in booted:
            subprocess.run(["xcrun", "simctl", "shutdown", udid], capture_output=True)
    print(f"{time.time()-began:.0f} s, logs in {folder}")
    sys.exit(1 if errors or shaky or broken else 0)


if __name__ == "__main__":
    main()
