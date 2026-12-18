"""The app on the desktop (#40): `make install-app` and `make uninstall-app`, into a temporary
folder, never the real ~/.local/share; and the package listing every command."""
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
from canpico_app import desktop  # noqa: E402

VALIDATE = shutil.which("desktop-file-validate")


@pytest.fixture(autouse=True)
def no_real_home(monkeypatch, tmp_path):
    """Every test's data home is its own folder."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))


def a_clone(tmp_path, name):
    clone = tmp_path / name
    clone.mkdir()
    launcher = clone / "canpico-app"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    return clone


def keys(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def test_install_writes_the_entry_and_the_icons(tmp_path):
    home = tmp_path / "share"
    paths = desktop.install()
    assert paths == [home / "applications" / "io.github.ctrmint.CANPico.desktop",
                     home / "icons/hicolor/scalable/apps/io.github.ctrmint.CANPico.svg",
                     home / "icons/hicolor/symbolic/apps/io.github.ctrmint.CANPico-symbolic.svg"]
    k = keys(paths[0].read_text())
    assert k["Exec"] == str(ROOT.resolve() / "canpico-app") and k["Icon"] == desktop.APP_ID
    assert k["Type"] == "Application" and k["Name"] == "CANPico" and k["Terminal"] == "false"
    assert k["StartupWMClass"] == desktop.APP_ID
    for src, dst in zip(desktop.ICON_FILES, paths[1:]):
        assert dst.read_bytes() == (desktop.ICONS / src).read_bytes()
    assert not list((home / "icons").rglob("icon-theme.cache"))          # no cache to go stale


def test_the_window_and_the_file_share_the_apps_id():
    app = (ROOT / "canpico_app" / "app.py").read_text()
    assert "APP_ID = desktop.APP_ID" in app and "application_id=app_id" in app
    assert desktop.APP_ID == "io.github.ctrmint.CANPico"


@pytest.mark.skipif(VALIDATE is None, reason="desktop-file-validate isn't installed (desktop-file-utils)")
@pytest.mark.parametrize("name", ["canpico-capture", "my clone", 'odd "$name` 100%\\'])
def test_the_entry_validates_and_runs_the_clones_launcher(tmp_path, name):
    clone = a_clone(tmp_path, name)
    entry = desktop.install(clone=clone)[0]
    r = subprocess.run([VALIDATE, str(entry)], capture_output=True, text=True)
    assert r.returncode == 0 and not r.stdout.strip(), r.stdout + r.stderr
    exec_ = keys(entry.read_text())["Exec"]
    assert unquote(exec_) == [str(clone.resolve() / "canpico-app")]


def unquote(value):
    """The Exec key back to its arguments, as the Desktop Entry Specification reads it: the string
    escapes first, then the quoting, then %% for %."""
    s = value.replace("\\\\", "\\")
    args, cur, quoted, i = [], "", False, 0
    while i < len(s):
        c = s[i]
        if quoted and c == "\\" and i + 1 < len(s) and s[i + 1] in '"`$\\':
            cur += s[i + 1]
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif c == " " and not quoted:
            args.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    args.append(cur)
    return [a.replace("%%", "%") for a in args]


def test_exec_quoting():
    assert desktop.exec_quote("/home/x/canpico-capture/canpico-app") == "/home/x/canpico-capture/canpico-app"
    assert desktop.exec_quote("/home/x/my clone/canpico-app") == '"/home/x/my clone/canpico-app"'
    assert desktop.exec_quote('/a"b$c`d\\e') == '"/a\\"b\\$c\\`d\\\\e"'
    assert desktop.exec_quote("/a/100%/x") == "/a/100%%/x"


def test_uninstall_takes_only_its_own(tmp_path):
    home = tmp_path / "share"
    desktop.install()
    other = home / "applications" / "org.example.Other.desktop"
    other.write_text("[Desktop Entry]\n")
    other_icon = home / "icons/hicolor/scalable/apps/org.example.Other.svg"
    other_icon.write_text("<svg/>")
    gone = desktop.uninstall()
    assert len(gone) == 3 and not any(p.exists() for p in gone)
    assert other.exists() and other_icon.exists()
    assert desktop.uninstall() == []


def test_refused_without_the_launcher(tmp_path, monkeypatch, capsys):
    with pytest.raises(desktop.Refused, match="isn't there, or can't be run"):
        desktop.install(clone=tmp_path)
    monkeypatch.setattr(desktop, "CLONE", tmp_path)                # as `make install-app` runs it
    assert desktop.main(["install"]) == 1
    assert "isn't there, or can't be run" in capsys.readouterr().err
    assert not (tmp_path / "share").exists()


@pytest.mark.skipif(shutil.which("make") is None, reason="make isn't installed")
def test_make_install_app_and_uninstall_app(tmp_path):
    env = {**os.environ, "XDG_DATA_HOME": str(tmp_path / "share")}
    r = subprocess.run(["make", "-s", "install-app"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "wrote " + str(tmp_path / "share" / "applications" / "io.github.ctrmint.CANPico.desktop") in r.stdout
    r = subprocess.run(["make", "-s", "uninstall-app"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.count("removed ") == 3
    assert desktop.main(["sideways"]) == 2


def test_a_relative_data_home_is_ignored(monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", "share")                  # the spec: relative ones are invalid
    assert desktop.data_home() == Path.home() / ".local" / "share"


def test_the_icons():
    """Both icons parse; the symbolic one is 16 px and uses fills only, so GTK can recolour it."""
    ns = "{http://www.w3.org/2000/svg}"
    big = ET.parse(desktop.ICONS / desktop.ICON_FILES[0]).getroot()
    sym = ET.parse(desktop.ICONS / desktop.ICON_FILES[1]).getroot()
    assert big.tag == ns + "svg" and big.get("viewBox") == "0 0 128 128"
    assert sym.get("viewBox") == "0 0 16 16"
    assert all(e.get("stroke") is None for e in sym.iter()) and sym.find(ns + "path").get("fill")


def test_the_package_lists_every_command():
    text = (ROOT / "pyproject.toml").read_text()
    commands = sorted(p.stem for p in ROOT.glob("canpico_*.py"))
    listed = re.search(r"py-modules = \[(.*?)\]", text, re.S).group(1)
    assert sorted(re.findall(r'"(canpico_\w+)"', listed)) == commands
    for c in commands:
        assert f'"{c}:main"' in text and "\ndef main(" in (ROOT / f"{c}.py").read_text()
    assert "icons/hicolor/*/apps/*.svg" in text
