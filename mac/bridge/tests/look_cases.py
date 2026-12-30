"""Settings through the real worker in private homes. No desktop applications."""
import json
import os
import subprocess
import sys
import time

from run_worker import BRIDGE, NEW, eventually, fixture, pair


FAKE = r'''
import json
from pathlib import Path
import sys
import time

home = Path.home()
op, *args = sys.argv[1:]
path = str(home / "outside/lake.jpg")
print(path, file=sys.stderr)
with (home / "calls").open("a") as log:
    print(op, file=log)
sky = home / "sky"
wall = home / "wall"
if op == "list":
    if (home / "broken").exists():
        print(path)
        sys.exit(1)
    def row(key, value, *values):
        return dict(key=key, label=key, value=value, path=path,
                    options=[dict(value=v, label=path if v.endswith(".jpg") else v) for v in values])
    outside = [] if (home / "gone").exists() else [path]
    rows = [row("icon", "official", "official"),
            row("wallpaper", wall.read_text() if wall.exists() else "plain", "plain", "red rose.jpg", *outside),
            row("sky", sky.read_text() if sky.exists() else "on", "on", "off"),
            row("strength", "medium", "light", "medium"),
            row("claude.model", "opus", "", "opus"), row("claude.access", "ask", "ask", "full"),
            row("other", path, path)]
    print(json.dumps(dict(settings=rows, files=[str(wall), str(sky), str(home / "none")])))
elif op == "picture":
    value, *known = args
    stamp = "a1b2" + str(len(value))
    print(json.dumps(dict(stamp=stamp, path=path) if known == [stamp] else dict(stamp=stamp, jpeg="AAAA", path=path)))
elif op == "set":
    key, value = args
    if (home / "slow").exists():
        time.sleep(20)
    time.sleep(.12)
    if key == "wallpaper":
        wall.write_text(value)
    elif key == "sky":
        sky.write_text(value)
    else:
        print(json.dumps(dict(error="unknown")))
        sys.exit(1)
    print(json.dumps(dict(changed={key: value}, reloaded=False, private=path)))
'''


def install(phone, script=FAKE):
    assert "look" not in phone.features
    phone.finish()
    path = phone.base / ".config/herdr/desk/look.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script)
    phone.start()
    assert "look" in phone.features
    return path


def page(phone):
    phone.send("look.get", nonce="settings_read")
    result = phone.get("look")
    assert result["nonce"] == "settings_read"
    assert [row["key"] for row in result["items"]] == ["wallpaper", "strength", "sky", "icon"]
    assert str(phone.base) not in json.dumps(result)
    return result


def look_absent():
    with fixture(real_worker=True) as (phone, server):
        assert "look" not in phone.features
        phone.send("look.get", nonce="settings_read")
        assert phone.get("error")["code"] == "unavailable"
        phone.act("look.set", "rejected", "unavailable", key="sky", value="off")
        phone.finish()
        path = phone.base / ".config/herdr/desk/look.py"
        path.parent.mkdir(parents=True)
        target = phone.base / "standin.py"
        target.write_text(FAKE)
        path.symlink_to(target)
        phone.start()
        assert "look" not in phone.features and not server.effects


def look_pictures():
    with fixture(real_worker=True) as (phone, server):
        install(phone)
        home = phone.base
        view = page(phone)
        assert view["defaults"] == dict(claude=dict(model="opus", access="ask"), codex={}, agy={})
        choices = view["items"][0]["choices"]
        assert choices[1] == dict(id="red rose.jpg", label="red rose")
        picture = choices[2]["id"]
        assert choices[2]["label"] == "lake" and "/" not in picture
        assert page(phone)["items"][0]["choices"] == choices
        for key, value in (("undo", ""), ("shell.access", "full"), ("claude.debug", "full"),
                           ("claude.model", "haiku"), ("wallpaper", "new.jpg"), ("sky", 1),
                           ("wallpaper", str(home / "outside/lake.jpg")), ("sky", "off\n")):
            phone.act("look.set", "rejected", "invalid", key=key, value=value)
        assert "set" not in (home / "calls").read_text().splitlines()
        request = dict(nonce="new_picture", key="wallpaper", value=picture)
        result = phone.act("look.set", **request)
        assert result["reload"] is True and result["look"]["items"][0]["value"] == picture
        assert (home / "wall").read_text() == str(home / "outside/lake.jpg")
        assert str(home) not in json.dumps(result)
        assert phone.act("look.set", **request) == result
        phone.act("look.set", "rejected", "mismatch", **dict(request, value="plain"))
        phone.finish()
        phone.start()
        assert phone.act("look.set", **request) == dict(result, conn=phone.conn)
        assert (home / "calls").read_text().splitlines().count("set") == 1
        plain = phone.act("look.set", key="wallpaper", value="plain")
        phone.finish()
        phone.start()
        before = (home / "calls").read_text().splitlines()
        keys = [request["nonce"], plain["nonce"]]
        phone.send("outcome", nonces=keys)
        for key in keys:
            reply = phone.outcome(key)
            assert reply["reload"] and reply["look"]["items"][0]["value"] == "plain"
        assert (home / "calls").read_text().splitlines() == before + ["list"]
        (home / "gone").touch()
        phone.act("look.set", "rejected", "invalid", key="wallpaper", value=picture)
        assert (home / "calls").read_text().splitlines().count("set") == 2
        assert b"red rose.jpg" not in (home / "state/ledger.db").read_bytes()
        phone.act("look.set", "rejected", "invalid", key="strength", value="light")
        (home / "broken").touch()
        phone.send("look.get", nonce="read_broken")
        error = phone.get("error")
        assert error["code"] == "unavailable" and str(home) not in json.dumps(error)
        assert not server.effects


def look_picture():
    with fixture(real_worker=True) as (phone, server):
        assert "look.picture" not in phone.features
        install(phone)
        assert "look.picture" in phone.features
        home = phone.base
        ident = page(phone)["items"][0]["choices"][2]["id"]

        def ask(key, **fields):
            phone.send("look.picture", nonce=key, **fields)
            return phone.get("look.picture")
        first = ask("see_picture", id=ident)
        assert (first["nonce"], first["id"], first["jpeg"]) == ("see_picture", ident, "AAAA")
        assert str(home) not in json.dumps(first) and first.keys() == {"type", "nonce", "id", "stamp", "jpeg", "conn"}
        again = ask("see_picture_again", id=ident, stamp=first["stamp"])
        assert again["stamp"] == first["stamp"] and "jpeg" not in again
        assert ask("see_other_file", id="red rose.jpg", stamp=first["stamp"])["jpeg"] == "AAAA"
        for key, fields, code in (("not_offered", dict(id="new.jpg"), "gone"), ("no_path_here", dict(id=str(home / "outside/lake.jpg")), "gone"),
                                  ("odd_stamp_1", dict(id=ident, stamp="../x"), "invalid"), ("without_id", {}, "invalid")):
            phone.send("look.picture", nonce=key, **fields)
            assert phone.get("error")["code"] == code, key
        # What is changed on the Mac is told, once, and by nobody asked.
        time.sleep(2.3)
        (home / "wall").write_text("red rose.jpg")
        told = phone.get("look")
        assert "nonce" not in told and told["items"][0]["value"] == "red rose.jpg" and str(home) not in json.dumps(told)
        assert not server.effects


def look_serial():
    with pair(real_worker=True) as (phone, desk, server):
        install(phone)
        desk.finish()
        desk.start()
        calls = phone.base / "calls"
        first = phone.issue("look.set", key="sky", value="off")
        eventually(lambda: calls.exists() and "set" in calls.read_text())
        second = desk.issue("look.set", key="sky", value="on")
        phone.ping(limit=.3)
        assert phone.outcome(first)["look"]["items"][2]["value"] == "off"
        assert desk.outcome(second)["look"]["items"][2]["value"] == "on"
        assert calls.read_text().splitlines() == ["list", "set", "list"] * 2
        assert not server.effects


def look_timeout():
    with fixture(real_worker=True) as (phone, server):
        install(phone)
        (phone.base / "slow").touch()
        start = time.monotonic()
        request = dict(nonce="slow_setting", key="sky", value="off")
        key = phone.issue("look.set", **request)
        eventually(lambda: (phone.base / "calls").exists() and "set" in (phone.base / "calls").read_text())
        phone.ping(limit=.3)
        reply = phone.outcome(key, "unknown", "unavailable", timeout=8)
        assert 5.5 < time.monotonic() - start < 8
        assert phone.act("look.set", "unknown", "unavailable", **request) == reply
        assert (phone.base / "calls").read_text().splitlines().count("set") == 1
        assert not server.effects


def look_real():
    with fixture(real_worker=True) as (phone, server):
        home = phone.base
        pictures = home / ".config/ghostty/backgrounds"
        pictures.mkdir(parents=True)
        (pictures / "山 (2).png").write_bytes(b"sample")
        # Run the home's actual command entry point, replacing both external calls.
        real = BRIDGE.parent / "desktop/desk/look.py"
        (home / "bridge").symlink_to(BRIDGE, target_is_directory=True)
        (home / ".custom").mkdir(exist_ok=True)
        (home / ".custom/models_cache.json").write_text(json.dumps(dict(models=[
            dict(slug="gpt-6.2-sol", display_name="GPT-6.2 Sol", visibility="list", supported_reasoning_levels=[])])))
        (home / "home_look.py").write_bytes(real.read_bytes())
        wrapper = """
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("real", Path.home() / "home_look.py")
look = importlib.util.module_from_spec(spec)
spec.loader.exec_module(look)
look.ask_agy = lambda: None
look.tell = lambda: False
answer = look.main(sys.argv[1:])
print(json.dumps(answer))
sys.exit("error" in answer)
"""
        path = install(phone, wrapper)
        initial = page(phone)
        assert dict(id="山 (2).png", label="山 (2)") in initial["items"][0]["choices"]
        for key, value in (("claude.model", "opus"), ("claude.effort", "max"), ("claude.access", "ask"),
                           ("codex.model", "gpt-6.2-sol"), ("agy.access", "ask"), ("sky", "off")):
            reply = phone.act("look.set", key=key, value=value)
            assert reply["reload"] is False
        defaults = reply["look"]["defaults"]
        assert defaults["claude"] == dict(model="opus", effort="max", access="ask")
        assert defaults["agy"]["access"] == "ask" and defaults["codex"]["model"] == "gpt-6.2-sol"
        assert reply["look"]["items"][2]["value"] == "off"
        model = phone.act("look.set", key="claude.model", value="sonnet")
        assert model["look"]["defaults"]["claude"] == dict(model="sonnet", access="ask")
        clear = phone.act("look.set", key="claude.model", value="")
        assert clear["look"]["defaults"]["claude"] == dict(access="ask")
        request = dict(key="wallpaper", value="山 (2).png", nonce="real_picture")
        result = phone.act("look.set", **request)
        assert result["reload"] is True and result["look"]["items"][0]["value"] == request["value"]
        assert phone.act("look.set", **request) == result
        phone.send("outcome", nonces=[request["nonce"]])
        assert phone.outcome(request["nonce"]) == result
        assert subprocess.run([sys.executable, "-I", "-B", path, "undo"], capture_output=True,
                              env=dict(HOME=str(home)), timeout=3).returncode == 0
        assert page(phone)["items"][0]["value"] == initial["items"][0]["value"]
        assert not server.effects


def look_catalog():
    from run_engine import sources
    with fixture(real_worker=True) as (phone, server):
        sources(phone)
        (phone.base / ".config/ghostty").mkdir(parents=True)
        path = install(phone, (BRIDGE.parent / "desktop/desk/look.py").read_text())
        (path.parent / "bridge").symlink_to(BRIDGE, target_is_directory=True)
        settings = phone.base / ".config/herdr/desk-state/settings.json"

        def home():
            env = dict(HOME=str(phone.base), PATH=os.defpath, HERDR_LINK_CODEX_ROOTS=str(phone.base / ".custom"))
            data = subprocess.check_output([sys.executable, "-I", "-B", path, "list"], env=env, timeout=5)
            return {row["key"]: row for row in json.loads(data)["settings"]}

        settings.parent.mkdir(exist_ok=True)
        settings.write_text(json.dumps({"codex.model": "missing", "codex.effort": "later"}))
        old = home()
        for key, value in (("codex.model", "missing"), ("codex.effort", "later")):
            assert old[key]["value"] == value and dict(value=value, label=value) in old[key]["options"]
        assert page(phone)["defaults"]["codex"] == dict(model="missing", effort="later", access="full")
        for kind in ("claude", "codex", "agy"):
            phone.send("engine.list", kind=kind, nonce="read_models")
            rows = phone.get("engine")["models"]
            assert rows
            for row in rows:
                model = row["model"]
                view = phone.act("look.set", key=kind+".model", value=model)["look"]
                now = home()
                assert now[kind+".model"]["value"] == model
                assert now[kind+".model"]["options"][1:] == [dict(value=r["model"], label=r["label"]) for r in rows]
                assert [item["value"] for item in now[kind+".effort"]["options"]] == ["", *row["efforts"]]
                for level in row["efforts"] or [None]:
                    wanted = dict(model=model)
                    args = ["-m" if kind == "codex" else "--model", model]
                    if level:
                        view = phone.act("look.set", key=kind+".effort", value=level)["look"]
                        wanted["effort"] = level
                        args += ["-c", f'model_reasoning_effort="{level}"'] if kind == "codex" else ["--effort", level]
                    assert view["defaults"][kind] == dict(wanted, access="full"), (kind, row, level)
                    saved = json.loads(settings.read_bytes())
                    assert {k.split(".")[1]: v for k, v in saved.items() if k.startswith(kind+".")} == wanted
                    server.panes.pop(NEW, None)
                    result = phone.act("launch", kind=kind, access="ask")
                    assert server.attempts[-1][1]["args"] == args, (kind, row, level)
                    assert result["engine"] == dict(wanted, label=row["label"])
        assert "agy.effort" not in saved
        phone.act("look.set", "rejected", "invalid", key="agy.effort", value="high")


cases = [look_absent, look_pictures, look_picture, look_serial, look_timeout, look_real, look_catalog]
