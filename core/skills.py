"""
core/skills.py — Skill library: loading, matching, saving and running skills.

A skill is a folder under skills/:
    skill.yaml   metadata + trigger phrases + keywords + questions + plan steps
    NOTES.md     learned how-to knowledge (from the web / built in)
    steps.py     optional executable entrypoint: run(inp) -> {"ok","message","data"}

Built-in skills live next to learned ones. Skills Jarvis learns from the web
are saved as ordinary editable files here (kind: "learned", or "knowledge"
when no local LLM was available to draft executable code).
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import yaml

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{1,48}$")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    s = re.sub(r"_+", "_", s)[:40]
    return s or "skill"


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


@dataclass
class Skill:
    slug: str
    name: str
    description: str = ""
    triggers: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    plan_steps: list[str] = field(default_factory=list)
    requires_internet: bool = False
    permissions: list[str] = field(default_factory=list)
    kind: str = "builtin"          # builtin | learned | knowledge
    version: int = 1
    sources: list = field(default_factory=list)
    learned_at: str = ""
    author: str = "jarvis"
    entrypoint: str = "steps.py"
    dir: Path = field(default_factory=Path)
    notes: str = ""
    stats: dict = field(default_factory=dict)

    @property
    def runnable(self) -> bool:
        """True when this skill has executable steps (knowledge drafts do not)."""
        return self.kind != "knowledge" and bool(self.entrypoint) and (self.dir / self.entrypoint).exists()

    def sources_short(self, limit: int = 3) -> list[str]:
        out = []
        for s in self.sources or []:
            if isinstance(s, dict):
                out.append(str(s.get("title") or s.get("url") or s))
            else:
                out.append(str(s))
            if len(out) >= limit:
                break
        return out

    def to_meta(self) -> dict:
        return {
            "name": self.name,
            "slug": self.slug,
            "description": self.description,
            "kind": self.kind,
            "version": self.version,
            "author": self.author,
            "learned_at": self.learned_at,
            "triggers": list(self.triggers),
            "keywords": list(self.keywords),
            "questions": list(self.questions),
            "plan_steps": list(self.plan_steps),
            "requires_internet": bool(self.requires_internet),
            "permissions": list(self.permissions),
            "entrypoint": self.entrypoint,
            "sources": list(self.sources),
            "stats": dict(self.stats),
        }


@dataclass
class SkillResult:
    ok: bool
    message: str = ""
    data: dict = field(default_factory=dict)
    log_path: str = ""
    duration: float = 0.0
    timed_out: bool = False


class SkillLibrary:
    def __init__(self, config: dict, root: Optional[Path] = None):
        self.config = config or {}
        mem = self.config.get("memory", {}) or {}
        self.root = Path(root) if root else Path(mem.get("skills_dir") or (_project_root() / "skills"))
        self.root.mkdir(parents=True, exist_ok=True)
        log_path = Path(mem.get("task_log_path") or (_project_root() / "logs" / "task_log.jsonl"))
        self.logs_dir = log_path.parent / "skills"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.skills: dict[str, Skill] = {}
        self.reload()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------
    def reload(self) -> None:
        skills: dict[str, Skill] = {}
        try:
            dirs = sorted(self.root.iterdir(), key=lambda p: p.name)
        except Exception:
            dirs = []
        for d in dirs:
            if not d.is_dir() or d.name.startswith(("_", ".", "__")):
                continue
            meta_path = d / "skill.yaml"
            if not meta_path.exists():
                continue
            try:
                meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
            except Exception as exc:
                print(f"[Skills] Skipping {d.name}: bad skill.yaml ({exc})")
                continue
            if not isinstance(meta, dict):
                continue
            slug = str(meta.get("slug") or d.name).strip().lower()
            notes_path = d / "NOTES.md"
            notes = notes_path.read_text(encoding="utf-8", errors="replace") if notes_path.exists() else ""
            sk = Skill(
                slug=slug,
                name=str(meta.get("name") or slug.replace("_", " ").title()),
                description=str(meta.get("description") or ""),
                triggers=[str(x).lower() for x in (meta.get("triggers") or [])],
                keywords=[str(x).lower() for x in (meta.get("keywords") or [])],
                questions=[str(x) for x in (meta.get("questions") or [])],
                plan_steps=[str(x) for x in (meta.get("plan_steps") or [])],
                requires_internet=bool(meta.get("requires_internet", False)),
                permissions=[str(x) for x in (meta.get("permissions") or [])],
                kind=str(meta.get("kind") or "builtin"),
                version=int(meta.get("version") or 1),
                sources=list(meta.get("sources") or []),
                learned_at=str(meta.get("learned_at") or ""),
                author=str(meta.get("author") or "jarvis"),
                entrypoint=str(meta.get("entrypoint") or "steps.py"),
                dir=d,
                notes=notes,
                stats=dict(meta.get("stats") or {}),
            )
            skills[slug] = sk
        self.skills = skills

    def list_skills(self) -> list[Skill]:
        return [self.skills[k] for k in sorted(self.skills)]

    def get(self, slug_or_name: str) -> Optional[Skill]:
        key = str(slug_or_name or "").strip().lower()
        if key in self.skills:
            return self.skills[key]
        key2 = slugify(key)
        if key2 in self.skills:
            return self.skills[key2]
        for s in self.skills.values():
            if s.name.lower() == key:
                return s
        return None

    def unique_slug(self, base: str) -> str:
        s = slugify(base)
        if not SLUG_RE.match(s):
            s = "skill_" + s
        s = s[:40]
        candidate = s
        n = 2
        while candidate in self.skills:
            candidate = f"{s}_{n}"
            n += 1
        return candidate

    # ------------------------------------------------------------------
    # Matching
    # ------------------------------------------------------------------
    @staticmethod
    def _phrase_in(text: str, phrase: str) -> bool:
        words = [re.escape(w) for w in phrase.split() if w]
        if not words:
            return False
        pat = r"(?<![a-z0-9])" + r"\s+".join(words) + r"(?![a-z0-9])"
        return re.search(pat, text) is not None

    def score(self, skill: Skill, request: str) -> float:
        t = re.sub(r"\s+", " ", str(request or "").lower()).strip()
        if not t:
            return 0.0
        score = 0.0
        for trig in skill.triggers:
            if self._phrase_in(t, trig):
                score += 4.0 + 0.75 * len(trig.split())
        for kw in skill.keywords:
            if self._phrase_in(t, kw):
                score += 1.2
        for w in re.findall(r"[a-z0-9]+", skill.slug.replace("_", " ")):
            if len(w) > 2 and self._phrase_in(t, w):
                score += 0.6
        launchy = bool(re.match(r"^\s*(please\s+)?(open|launch|start|run|kholo|khol)\b", t)) and not re.search(
            r"\b(model|create|make|design|build|draw|3d|organi[sz]e|sort)\b", t
        )
        if skill.slug == "open_app" and launchy:
            score += 2.5
        if skill.slug == "blender_model" and re.search(r"\b(blender|bpy)\b", t) and re.search(
            r"\b(3d|model|mesh|sculpt|render|pencil|mug|cup|table|chair|dice|geometry)\b", t
        ):
            score += 2.0
        # An explicit intent to *search / research* should not be hijacked by a tool skill
        if re.match(r"^\s*(search|look up|google|research|find online)\b", t) and skill.slug not in ("web_research",):
            score *= 0.4
        return score

    def find(self, request: str) -> Optional[Skill]:
        best: Optional[Skill] = None
        best_score = 0.0
        for s in self.list_skills():
            sc = self.score(s, request)
            if sc > best_score:
                best, best_score = s, sc
        return best if best_score >= 3.5 else None

    # ------------------------------------------------------------------
    # Saving
    # ------------------------------------------------------------------
    def save_skill(
        self,
        meta: dict,
        notes: str = "",
        code: Optional[str] = None,
        files: Optional[dict] = None,
        bump: bool = True,
    ) -> Skill:
        """Create/update a skill folder on disk and reload the library."""
        name = str(meta.get("name") or meta.get("slug") or "New Skill").strip()
        slug = str(meta.get("slug") or "").strip().lower()
        if not slug or not SLUG_RE.match(slug):
            slug = slugify(slug or name)
        existing = self.skills.get(slug)
        if existing is not None and not bump:
            raise ValueError(f"skill already exists: {slug}")
        version = int(meta.get("version") or (existing.version + 1 if existing else 1))
        meta = dict(meta)
        meta["slug"] = slug
        meta["name"] = name
        meta["kind"] = str(meta.get("kind") or "learned")
        meta["version"] = version
        meta.setdefault("author", "jarvis")
        meta.setdefault("learned_at", datetime.now().isoformat(timespec="seconds"))
        meta.setdefault("description", "")
        meta.setdefault("triggers", [])
        meta.setdefault("keywords", [])
        meta.setdefault("questions", [])
        meta.setdefault("plan_steps", [])
        meta.setdefault("requires_internet", False)
        meta.setdefault("permissions", [])
        meta.setdefault("sources", [])
        meta.setdefault("entrypoint", "steps.py")
        meta.setdefault("stats", existing.stats if existing else {})
        if code is None and existing is not None and (existing.dir / existing.entrypoint).exists():
            # keep previously generated code unless new code is provided
            pass
        if code is None and existing is None:
            meta["kind"] = "knowledge"
            meta["entrypoint"] = ""
        if code is not None and not str(code).strip():
            code = None
        if code is not None:
            meta["entrypoint"] = str(meta.get("entrypoint") or "steps.py")

        d = self.root / slug
        d.mkdir(parents=True, exist_ok=True)
        if notes or existing is None:
            (d / "NOTES.md").write_text(notes or "", encoding="utf-8")
        if code is not None:
            (d / meta["entrypoint"]).write_text(code, encoding="utf-8")
        for fname, content in (files or {}).items():
            safe = Path(fname).name
            (d / safe).write_text(str(content), encoding="utf-8")
        (d / "skill.yaml").write_text(
            yaml.safe_dump(meta, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        self.reload()
        skill = self.skills[slug]
        print(f"[Skills] Saved skill '{slug}' (kind={skill.kind}, v{skill.version})")
        return skill

    def record_use(self, skill: Skill, ok: bool, message: str = "") -> None:
        """Update success statistics in skill.yaml + usage log."""
        try:
            stats = dict(skill.stats or {})
            stats["uses"] = int(stats.get("uses", 0)) + 1
            stats["successes"] = int(stats.get("successes", 0)) + (1 if ok else 0)
            stats["last_used"] = datetime.now().isoformat(timespec="seconds")
            stats["last_ok"] = bool(ok)
            stats["last_result"] = str(message or "")[:240]
            meta_path = skill.dir / "skill.yaml"
            data = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
            data["stats"] = stats
            meta_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
            skill.stats = stats
            with open(self.logs_dir / "usage.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "time": stats["last_used"], "skill": skill.slug, "ok": bool(ok),
                    "message": str(message or "")[:400],
                }, ensure_ascii=False) + "\n")
        except Exception as exc:
            print(f"[Skills] record_use failed: {exc}")

    # ------------------------------------------------------------------
    # Running
    # ------------------------------------------------------------------
    def run(
        self,
        skill: Skill,
        request: str,
        answers: Optional[dict] = None,
        context: Optional[dict] = None,
        timeout: float = 600,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> SkillResult:
        """Execute a skill's steps.py in an isolated subprocess."""
        t0 = time.time()
        if not skill.runnable:
            return SkillResult(False, "This skill has no executable steps yet (knowledge-only draft).", duration=0.0)

        run_id = f"{skill.slug}_{time.strftime('%Y%m%d_%H%M%S')}_{int((time.time() % 1) * 1000):03d}"
        run_dir = self.logs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        in_path = run_dir / "input.json"
        out_path = run_dir / "output.json"
        log_path = run_dir / "run.log"

        payload = {
            "request": request,
            "answers": answers or {},
            "context": context or {},
        }
        in_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        # Each subprocess gets the *effective* config (including runtime/test
        # overrides such as dry_run or output_dir), not just the file on disk.
        cfg_json = run_dir / "config.json"
        try:
            cfg_json.write_text(json.dumps(self.config, ensure_ascii=False, default=str), encoding="utf-8")
        except Exception:
            pass

        env = os.environ.copy()
        project_skills = str(_project_root() / "skills")
        py_path = os.pathsep.join([str(self.root), project_skills, str(_project_root())])
        if env.get("PYTHONPATH"):
            py_path += os.pathsep + env["PYTHONPATH"]
        env.update({
            "PYTHONPATH": py_path,
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "JARVIS_ROOT": str(_project_root()),
            "JARVIS_CONFIG_PATH": str(_project_root() / "config.yaml"),
            "JARVIS_CONFIG_JSON": str(cfg_json),
            "JARVIS_SKILL_INPUT": str(in_path),
            "JARVIS_SKILL_OUTPUT": str(out_path),
            "JARVIS_SKILL_DIR": str(skill.dir),
            "JARVIS_SKILL_LOG": str(log_path),
        })
        script = skill.dir / skill.entrypoint
        cmd = [sys.executable, "-u", str(script)]

        lines_q: "queue.Queue[Optional[str]]" = queue.Queue()
        final_event: dict = {}

        def reader(proc) -> None:
            try:
                for line in proc.stdout:  # type: ignore[union-attr]
                    lines_q.put(line.rstrip("\r\n"))
            except Exception:
                pass
            finally:
                lines_q.put(None)

        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(skill.dir), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=flags,
            )
        except Exception as exc:
            return SkillResult(False, f"Could not start skill: {exc}", duration=time.time() - t0)

        th = threading.Thread(target=reader, args=(proc,), daemon=True)
        th.start()

        log_lines: list[str] = []
        timed_out = False
        eof = False
        deadline = t0 + float(timeout)
        while not eof:
            if time.time() > deadline and proc.poll() is None:
                timed_out = True
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                line = lines_q.get(timeout=0.15)
            except queue.Empty:
                continue
            if line is None:
                eof = True
                break
            log_lines.append(line)
            if line.startswith("@@jarvis "):
                try:
                    ev = json.loads(line[len("@@jarvis "):])
                except Exception:
                    continue
                if ev.get("type") == "progress":
                    if on_progress:
                        try:
                            on_progress(str(ev.get("text", "")))
                        except Exception:
                            pass
                elif ev.get("type") == "result":
                    final_event = ev

        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        th.join(timeout=1.0)
        duration = time.time() - t0
        try:
            log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        except Exception:
            pass

        # Also read output.json if the stdout event was lost
        if not final_event and out_path.exists():
            try:
                data = json.loads(out_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "ok" in data:
                    final_event = {"type": "result", **data}
            except Exception:
                pass

        tail = [ln for ln in log_lines if not ln.startswith("@@jarvis ") and ln.strip()][-4:]
        tail_text = " | ".join(tail)[-400:]

        if timed_out:
            return SkillResult(False, f"Skill timed out after {int(timeout)}s.", log_path=str(log_path),
                               duration=duration, timed_out=True)
        if final_event:
            ok = bool(final_event.get("ok"))
            msg = str(final_event.get("message") or "")
            if not ok and not msg:
                msg = tail_text or f"Skill failed (exit code {proc.returncode})."
            return SkillResult(ok, msg, dict(final_event.get("data") or {}), str(log_path), duration)

        if proc.returncode == 0 and out_path.exists():
            return SkillResult(True, "Done.", {}, str(log_path), duration)
        msg = tail_text or f"Skill exited with code {proc.returncode} and no result."
        return SkillResult(False, msg, {}, str(log_path), duration)
