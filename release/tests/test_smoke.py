"""Run the real selection and cache checks with disposable source and no simulators."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import uitests

SMOKE = ["InboxUITests/testPairingExplainsARefusalAndGoesOnByItself", "MacsUITests/testAddingNamingAndForgetting"]


class Smoke(unittest.TestCase):
    def setUp(self):
        self.assertLessEqual(set(SMOKE), set(uitests.tests()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ios, self.built, self.tree = root / "ios", root / "built", root / "tree"
        (root / "assets").mkdir()
        for name in ("Source", "Vendor", "Tests", "UITests", "Resources", "NodeBridge"):
            (self.ios / name).mkdir(parents=True)
        (self.ios / "project.yml").touch()
        for name in SMOKE + ["MacsUITests/testEachMessageGoesToItsMac"]:
            cls, method = name.split("/")
            with (self.ios / "UITests" / (cls + ".swift")).open("a") as f:
                f.write(f"class {cls} {{\n    func {method}() {{}}\n}}\n")
        self.ran = []
        self.code = 0
        self.enterContext(patch.multiple(uitests, HERE=str(root), IOS=str(self.ios), TREE=str(self.tree),
                                         BUILT=str(self.built), TIMES=str(root / "times"), taken=set,
                                         simulators=self.sims, run=self.lane))
        self.enterContext(patch.object(uitests.signal, "signal"))
        self.enterContext(patch.object(uitests.subprocess, "run", self.tool))
        self.enterContext(redirect_stdout(io.StringIO()))

    def sims(self, kind):
        self.assertEqual(kind, "duo")
        return [dict(name="test", udid="fake", state="Booted")]

    def tool(self, command, **kwargs):
        if command[0] == "rsync":
            for part in ("ios", "assets"):
                shutil.copytree(self.ios.parent / part, self.tree / part, dirs_exist_ok=True)
        elif "build-for-testing" in command:
            folder = self.built / "Build/Products"
            folder.mkdir(exist_ok=True, parents=True)
            (folder / "test.xctestrun").touch()
        else:
            self.assertEqual(command[0], "xcodegen")
        return subprocess.CompletedProcess(command, self.code)

    def lane(self, folder, name, sim, todo, plan):
        self.ran.extend(todo)
        return {t: ("passed", 1, "") for t in todo}, 0

    def invoke(self, *args, error=None):
        self.ran.clear()
        folder = tempfile.mkdtemp(dir=self.ios.parent)
        with patch.object(uitests, "LAB", folder), patch.object(sys, "argv", ["uitests.py", *args]), \
                self.assertRaises(SystemExit) as ended:
            uitests.main()
        if error:
            self.assertIn(error, str(ended.exception.code))
            self.assertEqual(self.ran, [])
        else:
            self.assertEqual(ended.exception.code, 0)
            self.assertCountEqual(self.ran, SMOKE)

    def test_duo_smoke_and_changed_source(self):
        self.invoke("--build", "--smoke")
        self.invoke("--smoke")
        for name in ("Source/test.swift", "Vendor/SwiftMath/part.swift", "UITests/MacsUITests.swift", "Tests/shared.swift", "project.yml",
                     "Resources/scene.json", "NodeBridge/node.go", "_build/Node/Node.xcconfig", "../assets/scene.json"):
            with self.subTest(name=name):
                file = self.ios / name
                file.parent.mkdir(parents=True, exist_ok=True)
                with file.open("a") as f:
                    f.write("# edit\n")
                self.invoke("MacsUITests", error="--build")
                self.invoke("--smoke", "--build")

    def test_named_run_cannot_use_yesterdays_build(self):
        self.invoke("--on", "duo", "--build", *SMOKE)
        (self.ios / "Source/code.swift").write_text("// changed")
        self.invoke("--on", "duo", *SMOKE, error="--build")

    def test_missing_and_failed_rebuild_do_not_allow_reuse(self):
        self.invoke("--smoke", error="--build")
        self.invoke("--build", "--smoke")
        self.code = 65
        self.invoke("--build", "--smoke", error="failed")
        self.invoke("--smoke", error="--build")
