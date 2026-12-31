"""Every application pasteboard read needs an explicit user action."""
from pathlib import Path
import re
import unittest


class ClipboardTests(unittest.TestCase):
    def test_only_explicit_actions_read_the_pasteboard(self):
        source = Path(__file__).resolve().parents[1] / "Source"
        unexpected = []
        for path in source.rglob("*.swift"):
            function = ""
            lines = path.read_text().splitlines()
            for number, line in enumerate(lines, 1):
                if method := re.search(r"\bfunc (\w+)\(", line):
                    function = method[1]
                if "Clipboard." in line:
                    if (path.stem, function) == ("MessageEditor", "paste"):
                        continue
                    if path.stem == "Composer" and "onPicture:" in line:
                        continue
                    if path.stem == "FilesKey" and number > 1 and "Button(" in lines[number - 2]:
                        continue
                    unexpected.append(f"{path.name}:{number}")
                if "UIPasteboard" not in line:
                    continue
                if re.search(r"UIPasteboard\.general\.(string|url) = ", line):
                    continue
                if (path.stem, function) in {("MessageEditor", "paste"), ("KeyCatcher", "paste"),
                                             ("FilesKey", "pictures"), ("ToolRows", "copyCommand")}:
                    continue
                unexpected.append(f"{path.name}:{number}")
        self.assertEqual(sorted(unexpected), [])


if __name__ == "__main__":
    unittest.main()
