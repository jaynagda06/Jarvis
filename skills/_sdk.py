"""
skills/_sdk.py — tiny helper SDK for Jarvis skill scripts.

Every skill is a folder in skills/:
    skill.yaml   metadata (name, triggers, keywords, questions, plan steps...)
    NOTES.md     what Jarvis learned about how to do this (markdown)
    steps.py     optional executable: def run(inp): -> {"ok", "message", "data"}

SkillLibrary runs steps.py in a subprocess with:
    JARVIS_ROOT        project root
    JARVIS_SKILL_INPUT path to JSON {"request", "answers", "context"}
    JARVIS_SKILL_OUTPUT path where the final result JSON should be written
and keeps the skills/ folder + project root on PYTHONPATH, so scripts do:

    import _sdk

    def run(inp):
        _sdk.emit_progress("Working...")
        return {"ok": True, "message": "Done.", "data": {}}

    if __name__ == "__main__":
        _sdk.main(run)
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------
def project_root() -> Path:
    root = os.environ.get("JARVIS_ROOT")
    if root:
        return Path(root)
    return Path(__file__).resolve().parent.parent


def load_input() -> dict:
    path = os.environ.get("JARVIS_SKILL_INPUT", "")
    if path and Path(path).exists():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return {"request": "", "answers": {}, "context": {}}


def emit_progress(text: str) -> None:
    """Send a one-line progress update to the Jarvis capsule."""
    try:
        payload = json.dumps({"type": "progress", "text": str(text)}, ensure_ascii=False)
        print("@@jarvis " + payload, flush=True)
    except Exception:
        pass


def emit_result(ok: bool = True, message: str = "", data: Optional[dict] = None) -> None:
    """Emit the final result (written to the output file + stdout event)."""
    payload = {"type": "result", "ok": bool(ok), "message": str(message or ""), "data": data or {}}
    out_path = os.environ.get("JARVIS_SKILL_OUTPUT", "")
    if out_path:
        try:
            Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    print("@@jarvis " + json.dumps(payload, ensure_ascii=False), flush=True)


def main(run_fn: Callable[[dict], dict]) -> None:
    """Entry point wrapper: run(run_fn) -> emit result -> exit code."""
    inp = load_input()
    code = 0
    try:
        res = run_fn(inp) or {}
        ok = bool(res.get("ok", True))
        emit_result(ok=ok, message=res.get("message", ""), data=res.get("data") or {})
        code = 0 if ok else 1
    except SystemExit as exc:  # allow scripts to exit explicitly
        code = int(exc.code or 0) if isinstance(exc.code, int) else 1
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        emit_result(ok=False, message=f"{type(exc).__name__}: {exc}", data={})
        code = 1
    sys.stdout.flush()
    raise SystemExit(code)


# ---------------------------------------------------------------------------
# Config / answers helpers
# ---------------------------------------------------------------------------
def load_config() -> dict:
    # SkillLibrary passes the effective (in-memory) config as JSON per run.
    jpath = os.environ.get("JARVIS_CONFIG_JSON", "")
    if jpath and Path(jpath).exists():
        try:
            return json.loads(Path(jpath).read_text(encoding="utf-8")) or {}
        except Exception:
            pass
    cfg_path = os.environ.get("JARVIS_CONFIG_PATH") or str(project_root() / "config.yaml")
    try:
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def answer_text(inp: dict) -> str:
    """All free text the user gave (request + every answer), for keyword scanning."""
    parts = [str(inp.get("request", ""))]
    answers = inp.get("answers") or {}
    if isinstance(answers, dict):
        for k, v in answers.items():
            if isinstance(v, str) and k not in ("raw",):
                parts.append(v)
    return "\n".join(parts)


def find_in_text(patterns: list[str], text: str) -> Optional[str]:
    t = str(text or "")
    for pat in patterns:
        if re.search(pat, t, flags=re.I):
            return pat
    return None


def wants_yes(text: str, default: bool = True) -> bool:
    """Interpret yes/no answers; returns default when neither is present."""
    t = str(text or "").lower()
    if re.search(r"\b(no|nope|nahi|nahin|don'?t|do not|not now|skip)\b", t):
        return False
    if re.search(r"\b(yes|yeah|yep|sure|ok|okay|please|haan|ha|open|show|go ahead|do it)\b", t):
        return True
    return default


# ---------------------------------------------------------------------------
# App / Blender helpers
# ---------------------------------------------------------------------------
def find_blender(config: Optional[dict] = None) -> Optional[str]:
    """Locate blender.exe (config, env var, PATH, standard install folders)."""
    config = config if config is not None else load_config()
    try:
        configured = str(((config.get("skills") or {}).get("blender") or {}).get("executable") or "").strip()
    except Exception:
        configured = ""
    candidates: list[str] = []
    if configured:
        candidates.append(configured)
    env_path = os.environ.get("BLENDER_PATH", "").strip()
    if env_path:
        candidates.append(env_path)
    found = shutil.which("blender")
    if found:
        candidates.append(found)
    patterns = [
        r"C:\Program Files\Blender Foundation\Blender *\blender.exe",
        r"C:\Program Files (x86)\Blender Foundation\Blender *\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender\blender.exe",
        r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
        r"D:\SteamLibrary\steamapps\common\Blender\blender.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Blender Foundation\Blender *\blender.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\blender.exe"),
    ]
    for pat in patterns:
        matches = sorted(glob.glob(pat))
        if matches:
            candidates.extend(reversed(matches))  # newest/highest version first

    for c in candidates:
        try:
            p = Path(os.path.expandvars(c)).expanduser()
            if p.is_file():
                return str(p)
        except Exception:
            continue
    return None


def run_blender(
    blender: str,
    script_path: str,
    blend_out: str,
    render_out: str = "",
    timeout: int = 300,
    extra_env: Optional[dict] = None,
    on_output: Optional[Callable[[str], None]] = None,
) -> subprocess.CompletedProcess:
    """Run a bpy script in headless Blender to build + save + render a model."""
    env = os.environ.copy()
    env["JARVIS_BLEND_OUT"] = str(blend_out)
    env["JARVIS_RENDER_OUT"] = str(render_out or "")
    if extra_env:
        env.update(extra_env)
    cmd = [
        blender, "--background", "--factory-startup",
        "--python-exit-code", "1", "--python", str(script_path),
    ]
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    proc = subprocess.run(
        cmd, env=env, cwd=str(Path(script_path).parent),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=flags,
    )
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if on_output:
        try:
            on_output(out)
        except Exception:
            pass
    return proc


def log(message: str) -> None:
    """Print a normal log line (captured in the skill run log, not shown in UI)."""
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)
