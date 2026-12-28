"""Collect module and package-parent license files for the iOS build graph."""
from pathlib import Path
import os
import sys

notices = {}
for line in sys.stdin:
    module, root, directory = line.rstrip("\n").split("|")
    if module.startswith("herdr.local/"):
        continue
    folder = Path(directory)
    base = Path(os.environ["GOROOT"] if module=="Go" else root)
    if module == "Go" and not directory:
        continue  # compiler intrinsic
    assert folder.is_relative_to(base), module
    texts = notices.setdefault(module, {})
    while True:
        for item in folder.iterdir():
            if item.is_file() and item.stem.upper() in ("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT"):
                texts[str(item.relative_to(base))] = item.read_text()
        if folder == base:
            break
        folder = folder.parent

print("Third-party software in the Herdr Link embedded connection")
print("Go runtime and iOS dependency graph, including code subject to dead stripping.")
if os.getenv("LAB_STOCK") != "1":
    print("Herdr Link changes Tailscale netmon to use polling if Darwin denies the route socket.")
for module, texts in sorted(notices.items()):
    assert texts, "missing license for " + module
    print("\n" + module)
    if module.startswith("github.com/tailscale/wireguard-go "):
        print("Copyright (C) 2017-2023 WireGuard LLC. All Rights Reserved.")
    for filename, content in sorted(texts.items()):
        print(filename + "\n")
        print(content)
