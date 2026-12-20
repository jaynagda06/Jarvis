"""
skills/open_app/steps.py — open (launch) an installed Windows application.

Resolution order:
    1. Friendly alias table -> executable / shell target.
    2. Start Menu shortcuts (*.lnk) in the user + all-users Start Menu.
    3. executable on PATH (`shutil.which`).
    4. Windows "App Paths" registry entries.
    5. `os.startfile(name)` (ShellExecute).
Runs with context.dry_run (or skills.open_app.dry_run) to only report what
would be launched.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import _sdk

# alias -> (executable or shell target, friendly name)
ALIASES = {
    "notepad": ("notepad.exe", "Notepad"),
    "calculator": ("calc.exe", "Calculator"),
    "calc": ("calc.exe", "Calculator"),
    "paint": ("mspaint.exe", "Paint"),
    "ms paint": ("mspaint.exe", "Paint"),
    "file explorer": ("explorer.exe", "File Explorer"),
    "explorer": ("explorer.exe", "File Explorer"),
    "files": ("explorer.exe", "File Explorer"),
    "settings": ("ms-settings:", "Settings"),
    "windows settings": ("ms-settings:", "Settings"),
    "cmd": ("cmd.exe", "Command Prompt"),
    "command prompt": ("cmd.exe", "Command Prompt"),
    "terminal": ("wt.exe", "Windows Terminal"),
    "windows terminal": ("wt.exe", "Windows Terminal"),
    "powershell": ("powershell.exe", "PowerShell"),
    "task manager": ("taskmgr.exe", "Task Manager"),
    "control panel": ("control.exe", "Control Panel"),
    "snipping tool": ("snippingtool.exe", "Snipping Tool"),
    "photos": ("explorer.exe", "Photos"),
    "media player": ("wmplayer.exe", "Media Player"),
    "word": ("winword.exe", "Microsoft Word"),
    "excel": ("excel.exe", "Microsoft Excel"),
    "powerpoint": ("powerpnt.exe", "Microsoft PowerPoint"),
    "chrome": ("chrome.exe", "Google Chrome"),
    "google chrome": ("chrome.exe", "Google Chrome"),
    "edge": ("msedge.exe", "Microsoft Edge"),
    "microsoft edge": ("msedge.exe", "Microsoft Edge"),
    "firefox": ("firefox.exe", "Mozilla Firefox"),
    "brave": ("brave.exe", "Brave"),
    "browser": ("msedge.exe", "Microsoft Edge"),
    "vscode": ("code.cmd", "Visual Studio Code"),
    "vs code": ("code.cmd", "Visual Studio Code"),
    "visual studio code": ("code.cmd", "Visual Studio Code"),
    "code": ("code.cmd", "Visual Studio Code"),
    "spotify": ("spotify.exe", "Spotify"),
    "vlc": ("vlc.exe", "VLC"),
    "discord": ("discord.exe", "Discord"),
    "steam": ("steam.exe", "Steam"),
    "whatsapp": ("whatsapp.exe", "WhatsApp"),
    "telegram": ("telegram.exe", "Telegram"),
    "obs": ("obs64.exe", "OBS Studio"),
    "blender": ("blender.exe", "Blender"),
    "7zip": ("7zFM.exe", "7-Zip"),
    "7-zip": ("7zFM.exe", "7-Zip"),
    "winrar": ("WinRAR.exe", "WinRAR"),
    "power toys": ("PowerToys.exe", "PowerToys"),
    "powertoys": ("PowerToys.exe", "PowerToys"),
    "clock": ("ms-clock:", "Clock"),
    "camera": ("microsoft.windows.camera:", "Camera"),
    "store": ("ms-windows-store:", "Microsoft Store"),
    "microsoft store": ("ms-windows-store:", "Microsoft Store"),
}

_SHELL_PREFIX = ("ms-settings:", "ms-clock:", "microsoft.windows.camera:", "ms-windows-store:", "ms-")


def _all_lnks() -> list[Path]:
    roots = [
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
    ]
    out: list[Path] = []
    for r in roots:
        if r and Path(r).exists():
            try:
                out.extend(Path(r).rglob("*.lnk"))
            except OSError:
                pass
    return out


def _match_lnk(name: str) -> Path | None:
    key = re.sub(r"[^a-z0-9]+", "", name.lower())
    if not key:
        return None
    best = None
    for p in _all_lnks():
        stem = re.sub(r"[^a-z0-9]+", "", p.stem.lower())
        if stem == key:
            return p
        if best is None and (stem.startswith(key) or (len(key) >= 4 and key in stem)):
            best = p
    return best


def _app_paths_registry(exe: str) -> str | None:
    """Look up Windows 'App Paths' registry entries for an executable name."""
    try:
        import winreg
    except Exception:
        return None
    name = exe if exe.lower().endswith(".exe") else exe + ".exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in (
            rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}",
            rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{name}",
        ):
            try:
                with winreg.OpenKey(hive, sub) as k:
                    val, _ = winreg.QueryValueEx(k, "")
                    val = os.path.expandvars(str(val)).strip().strip('"')
                    if val and Path(val).exists():
                        return val
            except OSError:
                continue
    return None


def _special_folders() -> list[Path]:
    out = []
    for env, fallback in (("WINDIR", r"C:\Windows"), ("SystemRoot", r"C:\Windows")):
        v = os.environ.get(env) or fallback
        for exe in ("notepad.exe", "explorer.exe", "mspaint.exe", "calc.exe", "cmd.exe",
                    "taskmgr.exe", "control.exe", "snippingtool.exe", "wmplayer.exe"):
            p = Path(v) / "System32" / exe
            if p.exists():
                out.append(p)
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "PROGRAMFILES"):
        v = os.environ.get(env)
        if v:
            for exe in ("Google\\Chrome\\Application\\chrome.exe", "Microsoft\\Edge\\Application\\msedge.exe"):
                p = Path(v) / exe
                if p.exists():
                    out.append(p)
    return out


def _extract_app_name(inp: dict) -> str:
    answers = inp.get("answers") or {}
    request = str(inp.get("request") or "")
    candidates: list[tuple[int, str]] = []
    # answers to "which application..." question are the strongest signal
    if isinstance(answers, dict):
        for q, a in answers.items():
            if not isinstance(a, str) or q == "raw":
                continue
            ql = str(q).lower()
            if any(w in ql for w in ("which", "what", "app", "program", "application")):
                candidates.append((3, a))
            else:
                candidates.append((1, a))
    candidates.append((2, request))
    best = ""
    best_score = -1.0
    for prio, text in candidates:
        t = re.sub(r"\s+", " ", text).strip()
        if not t:
            continue
        low = t.lower()
        # find the earliest alias mentioned in the text
        for alias, (_target, label) in ALIASES.items():
            if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", low):
                # longer aliases (e.g. "file explorer") win over "explorer"
                sc = prio * 10 + len(alias) * 0.5
                if sc > best_score:
                    best_score, best = sc, label
        # a general "open X" pattern
        m = re.search(r"\b(?:open|launch|start|run|kholo|khol)\s+(?:the\s+)?(?:app\s+|application\s+|program\s+)?([a-zA-Z0-9][a-zA-Z0-9 .\-+#]{1,30})", t, re.I)
        if m:
            x = m.group(1).strip(" .")
            for junk in (" for me", " please", " app", " application", " now", " window"):
                if x.lower().endswith(junk):
                    x = x[: -len(junk)].strip()
            if x and x.lower() not in ("it", "that", "this", "up"):
                sc = prio * 8 + 1
                if sc > best_score:
                    best_score, best = sc, x
    return best


def _resolve(name: str) -> tuple[str | None, str, str]:
    """Return (target, kind, note). target None when not found."""
    q = re.sub(r"\s+", " ", str(name or "").strip().strip('"')).lower()
    if not q:
        return None, "", "no application name given"

    # 1. alias
    alias = ALIASES.get(q)
    if alias is None:
        for k in sorted(ALIASES, key=len, reverse=True):
            if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", q):
                alias = ALIASES[k]
                break
    if alias is not None:
        target, label = alias
        if target.startswith(_SHELL_PREFIX):
            return target, "shell", label
        for hit in (shutil.which(target), _app_paths_registry(target)):
            if hit:
                return hit, "exe", label
        if q in ("paint", "ms paint"):
            pass
        # fall through to other methods below with this target
        lnk = _match_lnk(label)
        if lnk:
            return str(lnk), "lnk", label
        return target, "exe", label  # let ShellExecute try

    # 2. start menu shortcut
    lnk = _match_lnk(q)
    if lnk:
        return str(lnk), "lnk", lnk.stem

    # 3. PATH
    for exe in (q, q + ".exe"):
        hit = shutil.which(exe)
        if hit:
            return hit, "exe", Path(hit).stem

    # 4. App Paths registry
    reg = _app_paths_registry(q.replace(" ", ""))
    if reg:
        return reg, "exe", Path(reg).stem

    # 5. bare executable name -> ShellExecute ("App Paths" / .exe paths)
    return q, "try", name.strip()


def run(inp: dict) -> dict:
    config = _sdk.load_config()
    acfg = (config.get("skills") or {}).get("open_app") or {}
    ctx = inp.get("context") or {}
    text = _sdk.answer_text(inp)
    # never launch web URLs through this skill (that's web/browser territory)
    if re.search(r"https?://", text, re.I) and "browser" not in text.lower():
        return {"ok": False, "message": "That looks like a web link rather than an installed app — shall I research it online instead?", "data": {}}

    name = _extract_app_name(inp)
    if not name:
        return {"ok": False, "message": "I couldn't tell which application you meant. Please name the app (for example Notepad, Calculator, Paint or Chrome).", "data": {}}

    dry_run = bool(ctx.get("dry_run") or acfg.get("dry_run"))
    target, kind, label = _resolve(name)
    if dry_run:
        return {"ok": True, "message": f"Dry run: I would open {label} ({target or 'not found'}).", "data": {"app": label, "target": target or "", "dry_run": True}}

    _sdk.emit_progress(f"Opening {label}...")
    try:
        flags = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
        if kind == "shell":
            os.startfile(target)  # type: ignore[attr-defined]
            launched = True
        elif kind == "lnk":
            os.startfile(target)  # type: ignore[attr-defined]
            launched = True
        elif target and Path(target).is_file():
            try:
                subprocess.Popen([target], cwd=str(Path(target).parent), creationflags=flags,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            except OSError:
                if os.name == "nt" and target.lower().endswith(".cmd"):
                    subprocess.Popen(["cmd.exe", "/c", target], creationflags=flags,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    raise
            launched = True
        elif target:
            # last resort: ShellExecute on the bare name (works for registered exes)
            os.startfile(target)  # type: ignore[attr-defined]
            launched = True
        else:
            launched = False
    except Exception as exc:
        return {"ok": False, "message": f"I couldn't find or open '{label}'. Is it installed? ({exc})", "data": {"app": label, "target": target or ""}}

    time.sleep(0.5)
    return {"ok": True, "message": f"Opened {label} for you, sir.", "data": {"app": label, "target": target or "", "launched": launched}}


if __name__ == "__main__":
    _sdk.main(run)
