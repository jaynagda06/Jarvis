"""
skills/blender_model/steps.py — flagship skill: build a 3D model in Blender.

Input (inp):
    request : the user's original request
    answers : {question: answer, ..., "raw": all answer text}
    context : {"dry_run": bool, "open_gui": bool, "output_dir": str}

Flow:
    1. Extract object type / colour / detail / size from the conversation.
    2. Find blender.exe (skills.blender.executable / PATH / standard folders).
    3. Script source: built-in procedural template (pencil, mug, table, dice,
       chair) — or, if the local LLM is available, LLM-drafted bpy code for
       anything else (AST-validated).  Template is the fallback if LLM code
       fails validation or rendering.
    4. Run `blender --background --factory-startup --python script.py` which
       builds the model, saves <name>.blend and renders <name>.png.
    5. Optionally open the saved .blend in the Blender GUI.

Set context.dry_run (or skills.blender.dry_run in config.yaml) to only write
the bpy script without launching Blender (handy on machines without Blender).
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import _sdk
import templates

ROOT = Path(os.environ.get("JARVIS_ROOT") or _sdk.project_root())
sys.path.insert(0, str(ROOT))

FORBIDDEN_NAMES = {
    "eval", "exec", "compile", "__import__", "open", "input",
    "globals", "locals", "vars", "getattr", "setattr", "delattr",
}
FORBIDDEN_MODULES = {
    "os", "sys", "subprocess", "shutil", "socket", "urllib", "http",
    "requests", "pathlib", "ctypes", "importlib", "pickle", "marshal",
    "builtins", "webbrowser", "multiprocessing", "threading", "signal",
}

LLM_SYSTEM = (
    "You write Blender 4.x Python (bpy) scripts. Output ONLY one complete Python script, no markdown. "
    "The script runs headlessly: blender --background --factory-startup --python script.py. "
    "Rules: start from an empty scene with bpy.ops.wm.read_factory_settings(use_empty=True); build the "
    "requested object procedurally using bpy.ops.mesh.primitive_* / bmesh / modifiers with nice "
    "Principled BSDF materials; scale the model to roughly 1-2 Blender units; centre it on the XY "
    "origin sitting on Z=0; add studio lights (area/point) and a camera looking at the model; at the "
    "end save the blend file to the path in the environment variable JARVIS_BLEND_OUT and, if "
    "JARVIS_RENDER_OUT is set and non-empty, render a still PNG of the camera view to that path using "
    "the CYCLES CPU engine with <= 48 samples. Only import bpy, bmesh, math, mathutils, os, random. "
    "Never use eval/exec/subprocess/network/extra file access — the harness saves and renders the scene afterwards "
    "(use only the bpy, bmesh, math, mathutils and random modules; do not import os or sys)."
)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    return (s[:40] or "model")


def validate_bpy_script(code: str) -> tuple[bool, str]:
    """Static AST safety + sanity check for LLM-drafted bpy scripts."""
    if not isinstance(code, str) or len(code.strip()) < 40:
        return False, "script too short"
    if len(code) > 60_000:
        return False, "script too long"
    # strip accidental fences
    m = re.search(r"```(?:python)?\s*(.*?)```", code, flags=re.S | re.I)
    if m:
        code = m.group(1)
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"syntax error: {exc}"
    imports_bpy = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top == "bpy":
                    imports_bpy = True
                if top in FORBIDDEN_MODULES:
                    return False, f"forbidden import: {top}"
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top == "bpy":
                imports_bpy = True
            if top in FORBIDDEN_MODULES:
                return False, f"forbidden import: {top}"
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            return False, f"forbidden name: {node.id}"
        elif isinstance(node, ast.Attribute) and node.attr in {
            "system", "popen", "spawn", "execv", "execve", "execl", "remove", "unlink", "rmdir",
            "rmtree", "urlopen", "read_text", "write_text", "read_bytes", "write_bytes",
        }:
            # block shell/filesystem helpers except harmless ones on our own paths
            if node.attr in {"system", "popen", "spawn", "execv", "execve", "execl", "rmdir", "rmtree", "urlopen"}:
                return False, f"forbidden call: .{node.attr}"
    if not imports_bpy:
        return False, "script does not import bpy"
    if "primitive_" not in code and "bmesh" not in code:
        return False, "script builds no geometry"
    return True, "ok"


def _llm_script(config: dict, prompt: str) -> str:
    """Return LLM-generated bpy script text, or '' when no LLM is available."""
    try:
        from core.brain import JarvisBrain
        brain = JarvisBrain(config)
        if not brain.available:
            return ""
        text = brain.chat([{"role": "user", "content": prompt}], system=LLM_SYSTEM,
                          max_new_tokens=1400, temperature=0.25)
        if not text:
            return ""
        m = re.search(r"```(?:python)?\s*(.*?)```", text, flags=re.S | re.I)
        return (m.group(1) if m else text).strip() + "\n"
    except Exception as exc:
        print(f"[blender_model] LLM draft unavailable: {exc}", flush=True)
        return ""


def _append_save_footer(code: str, samples: int = 24) -> str:
    """Make sure an LLM script saves the .blend and renders the preview."""
    footer = ""
    if "save_as_mainfile" not in code:
        footer += (
            "\nimport os as _os\n"
            "_blend = _os.environ.get('JARVIS_BLEND_OUT', '')\n"
            "if _blend:\n    bpy.ops.wm.save_as_mainfile(filepath=_blend)\n"
        )
    if "render.render" not in code:
        footer += (
            "\n_rend = _os.environ.get('JARVIS_RENDER_OUT', '')\n"
            "if _rend:\n"
            "    try:\n"
            "        _sc = bpy.context.scene\n"
            "        _sc.render.engine = 'CYCLES'\n"
            "        _sc.cycles.device = 'CPU'\n"
            "        _sc.cycles.samples = %d\n"
            "        _sc.render.resolution_x = 960\n"
            "        _sc.render.resolution_y = 720\n"
            "        _sc.render.filepath = _rend\n"
            "        bpy.ops.render.render(write_still=True)\n"
            "    except Exception as _e:\n"
            "        print('render failed:', _e)\n" % samples
        )
    return code.rstrip() + "\n" + footer


def _describe(text: str) -> dict:
    obj = templates.detect_object(text) or "custom"
    color_names = [n for n in templates.COLORS if re.search(r"\b" + n + r"\b", text or "", re.I)]
    m = re.search(r"(\d+(?:\.\d+)?)\s*(cm|centimet(?:er|re)s?|inch(?:es)?|mm)\b", text or "", re.I)
    size = m.group(0) if m else ""
    detail = "detailed" if templates.wants_detailed(text) else "simple"
    return {"object": obj, "colors": color_names[:3], "size": size, "detail": detail}


def run(inp: dict) -> dict:
    config = _sdk.load_config()
    bcfg = ((config.get("skills") or {}).get("blender") or {})
    ctx = inp.get("context") or {}
    request = str(inp.get("request") or "")
    details_text = _sdk.answer_text(inp)
    described = _describe(details_text)
    dry_run = bool(ctx.get("dry_run") or bcfg.get("dry_run"))
    output_root = Path(ctx.get("output_dir") or bcfg.get("output_dir") or (ROOT / "output" / "blender"))
    output_root.mkdir(parents=True, exist_ok=True)

    obj = described["object"]
    stamp = time.strftime("%Y%m%d_%H%M%S")
    job_dir = output_root / f"{_slug(obj)}_{stamp}"
    job_dir.mkdir(parents=True, exist_ok=True)
    name = _slug(obj if obj != "custom" else (re.sub(r"\s+", " ", details_text).strip()[:28] or "model"))
    blend_out = job_dir / f"{name}.blend"
    render_out = job_dir / f"{name}.png"
    script_path = job_dir / "script.py"

    _sdk.emit_progress(f"Writing the Blender script for the {obj if obj != 'custom' else 'model'}...")

    script = ""
    source = ""
    template = templates.build_template_script(obj, details_text) if obj != "custom" else None
    # Prefer the local LLM when it is available (it can follow colour/size/detail
    # nuances and handle arbitrary objects); templates are deterministic fallback.
    brain_available = False
    try:
        from core.brain import JarvisBrain
        brain_available = JarvisBrain(config).available
    except Exception:
        brain_available = False

    if brain_available:
        want = (
            f"User request: {request}\nAll details from the conversation:\n{details_text}\n"
            f"Detected object kind: {obj}. Detected colours: {', '.join(described['colors']) or 'choose tasteful default'}. "
            f"Size hint: {described['size'] or 'use classic real-world proportions'}. Detail: {described['detail']}.\n"
            "Write the complete Blender Python script now."
        )
        draft = _llm_script(config, want)
        if draft:
            ok, why = validate_bpy_script(draft)
            if ok:
                script = _append_save_footer(draft, samples=44 if described["detail"] == "detailed" else 24)
                source = "llm"
            else:
                print(f"[blender_model] LLM script rejected: {why}", flush=True)
                _sdk.emit_progress("Draft code looked unsafe — switching to my built-in Blender recipe.")

    if not script:
        if template:
            script, _ = template
            source = "template"
        else:
            # No LLM and no template for this object: deliver a knowledge note.
            return {
                "ok": False,
                "message": (
                    f"I don't have a built-in recipe for a {obj if obj != 'custom' else 'custom model'} yet, "
                    "and no local language model is available to write the Blender script. "
                    "Install the local model (see README) or ask me to teach myself — I'll research it online and save a skill."
                ),
                "data": {"object": obj, "needs_llm": True, "supported_offline": templates.SUPPORTED_WITHOUT_LLM, "dry_run": dry_run},
            }

    script_path.write_text(script, encoding="utf-8")
    print(f"[blender_model] script written ({source}, {len(script)} chars) -> {script_path}", flush=True)

    blender = _sdk.find_blender(config)
    if dry_run or not blender:
        if dry_run:
            return {
                "ok": True,
                "message": f"Dry run complete: I wrote the Blender script for the {obj} ({source} recipe) without launching Blender.",
                "data": {"object": obj, "script": str(script_path), "source": source, "dry_run": True, "blender": blender or ""},
            }
        return {
            "ok": False,
            "message": "I have the Blender script ready, but Blender itself wasn't found on this PC. Please install Blender (blender.org) or set skills.blender.executable in config.yaml, then ask me again.",
            "data": {"object": obj, "script": str(script_path), "source": source, "needs_blender": True},
        }

    _sdk.emit_progress(f"Opening Blender in the background — building the {obj}...")
    timeout = int(bcfg.get("timeout_s", 300) or 300)
    do_render = bool(bcfg.get("render", True))
    try:
        proc = _sdk.run_blender(
            blender, str(script_path), str(blend_out),
            str(render_out) if do_render else "", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": f"Blender took longer than {timeout} seconds and was stopped.", "data": {"script": str(script_path)}}

    out_tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-8:]
    log_path = job_dir / "blender.log"
    log_path.write_text((proc.stdout or "") + "\n" + (proc.stderr or ""), encoding="utf-8")

    render_ok = render_out.exists() and render_out.stat().st_size > 2000
    blend_ok = blend_out.exists() and blend_out.stat().st_size > 500

    if proc.returncode != 0 and not blend_ok:
        # LLM-generated script failed at runtime: fall back to the template if we have one
        if source == "llm" and template:
            print("[blender_model] LLM script failed in Blender — retrying with template", flush=True)
            _sdk.emit_progress("The generated script tripped over — retrying with my built-in recipe...")
            script, _ = template
            script_path.write_text(script, encoding="utf-8")
            proc = _sdk.run_blender(blender, str(script_path), str(blend_out),
                                    str(render_out) if do_render else "", timeout=timeout)
            source = "template"
            render_ok = render_out.exists() and render_out.stat().st_size > 2000
            blend_ok = blend_out.exists() and blend_out.stat().st_size > 500
        if proc.returncode != 0 and not blend_ok:
            err = " | ".join(l for l in out_tail if l.strip())[-300:]
            return {"ok": False, "message": f"Blender couldn't build the model: {err or 'unknown error'}. The failed script is at {script_path}.",
                    "data": {"object": obj, "script": str(script_path), "log": str(log_path)}}

    gui = bool(bcfg.get("open_gui", True)) and not ctx.get("no_gui", False) and blend_ok
    if gui:
        try:
            flags = 0
            subprocess.Popen([blender, str(blend_out)], creationflags=0x00000008 if os.name == "nt" else flags,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            print(f"[blender_model] could not open GUI: {exc}", flush=True)

    parts = [f"Blender built the {obj} model and saved it as {blend_out.name}"]
    if render_ok:
        parts.append("rendered a preview image")
    if gui:
        parts.append("and opened it in the Blender window")
    _sdk.emit_progress("Model ready!")
    return {
        "ok": True,
        "message": ", ".join(parts) + ".",
        "data": {
            "object": obj, "blend": str(blend_out), "render": str(render_out) if render_ok else "",
            "script": str(script_path), "source": source, "gui_opened": gui, "log": str(log_path),
            "dry_run": False,
        },
    }


if __name__ == "__main__":
    _sdk.main(run)
