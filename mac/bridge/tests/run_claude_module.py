"""The module inside Claude Code against a stand-in for its host, in Node. No Claude, no relay."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

HERE = Path(__file__).resolve().parent
NODE = shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin") or shutil.which("node")


class Module(unittest.TestCase):
    @unittest.skipUnless(NODE, "needs Node.js to run hooks/register.js")
    def test_scenarios(self):
        run = subprocess.run([NODE, HERE / "claude_module.mjs"], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=15)
        results = [json.loads(line) for line in run.stdout.splitlines()]
        for result in results:
            with self.subTest(result["name"]):
                if "open" in result:
                    self.assertFalse(result["ok"], "works now, take it off `open` in claude_module.mjs")
                else:
                    self.assertTrue(result["ok"], f"expected {result.get('expected')}, got {result.get('got')}")
        # A rejection that nobody hears, or a scenario that never ends, stops Node.
        self.assertEqual((run.returncode, run.stderr), (0, ""), f"after {len(results)} scenarios")


if __name__ == "__main__":
    unittest.main()
