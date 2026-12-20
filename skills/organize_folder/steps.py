"""
skills/organize_folder/steps.py — tidy a folder by sorting files into
category subfolders. Non-destructive: never overwrites, writes an undo log.

Categories by extension:
    Images, Documents, Videos, Audio, Archives, Code, Installers, Other
The undo log (JSON list of {src, dst}) is stored in logs/skills/folder_moves/.
Use context.dry_run (or skills.organize_folder.dry_run) to preview only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import _sdk

CATEGORIES = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".svg", ".raw", ".psd", ".ai"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".rtf", ".md", ".odt", ".ods",
                  ".csv", ".epub", ".pages", ".numbers", ".one"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg", ".3gp"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus", ".mid", ".midi"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".cab", ".iso"},
    "Code": {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".scss", ".json", ".yaml", ".yml", ".xml", ".c",
             ".cpp", ".h", ".hpp", ".cs", ".java", ".kt", ".go", ".rs", ".rb", ".php", ".sh", ".ps1", ".bat", ".sql",
             ".ipynb", ".toml", ".ini", ".cfg"},
    "Installers": {".exe", ".msi", ".msix", ".appx", ".dmg", ".pkg", ".deb", ".rpm"},
}
EXT_TO_CAT = {ext: cat for cat, exts in CATEGORIES.items() for ext in exts}
KNOWN_FOLDERS = {
    "downloads": "Downloads", "download": "Downloads", "desktop": "Desktop", "documents": "Documents",
    "document": "Documents", "pictures": "Pictures", "photos": "Pictures", "music": "Music",
    "videos": "Videos", "video": "Videos",
}

_SAFE_SKIP = {"desktop.ini", "thumbs.db", ".ds_store"}


def category_for(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in EXT_TO_CAT:
        return EXT_TO_CAT[ext]
    return "Other"


def resolve_folder(text: str) -> Path | None:
    t = str(text or "").strip()
    # 1. explicit quoted path
    for m in re.finditer(r'"([A-Za-z]:[^"]+)"', t):
        p = Path(os.path.expandvars(m.group(1).strip()))
        if p.is_dir():
            return p
    # 2. drive-letter path (up to end of line / sentence)
    for m in re.finditer(r"([A-Za-z]:\\[^\r\n\"']+?)(?=(?:\s+(?:and|with|please|into|so|then|but|or)\b)|$|[.;\n])", t, re.I):
        cand = m.group(1).strip().strip(".,;")
        p = Path(cand)
        if p.is_dir():
            return p
    # 3. ~/... or %USERPROFILE%
    for m in re.finditer(r"((?:~|%USERPROFILE%)[\\/][^\s\"']+)", t, re.I):
        p = Path(os.path.expandvars(m.group(1).replace("~", os.path.expanduser("~"))))
        if p.is_dir():
            return p
    # 4. known shell folders mentioned by name (prefer the one framed as "my X")
    home = Path(os.path.expanduser("~"))
    low = t.lower()
    for word in sorted(KNOWN_FOLDERS, key=len, reverse=True):
        if re.search(r"(?<![a-z])" + word + r"(?![a-z])", low):
            p = home / KNOWN_FOLDERS[word]
            if p.is_dir():
                return p
    return None


def _unique_dest(dst: Path) -> Path:
    if not dst.exists():
        return dst
    stem, suffix = dst.stem, dst.suffix
    n = 2
    while True:
        cand = dst.with_name(f"{stem} ({n}){suffix}")
        if not cand.exists():
            return cand
        n += 1


def run(inp: dict) -> dict:
    config = _sdk.load_config()
    ocfg = (config.get("skills") or {}).get("organize_folder") or {}
    ctx = inp.get("context") or {}
    text = _sdk.answer_text(inp)
    dry_run = bool(ctx.get("dry_run") or ocfg.get("dry_run"))
    folder = resolve_folder(text)
    if folder is None:
        return {"ok": False, "message": "I couldn't find that folder on this PC. Please give me the full path (for example C:\\Users\\Jay Nagda\\Downloads).", "data": {}}
    if folder == Path(folder.anchor) or folder == Path(os.path.expanduser("~")):
        return {"ok": False, "message": "I'd rather not reorganise a drive root or your whole user folder — please pick a specific folder like Downloads or Desktop.", "data": {}}

    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        return {"ok": False, "message": f"I couldn't read {folder}: {exc}", "data": {"folder": str(folder)}}

    moves: list[tuple[Path, Path, str]] = []
    skipped = 0
    for p in entries:
        try:
            if p.is_dir() or p.is_symlink() or not p.is_file():
                continue
            if p.name.startswith(".") or p.name.lower() in _SAFE_SKIP:
                continue
            if p.name.lower().endswith((".lnk", ".url", ".tmp", ".part", ".crdownload")):
                skipped += 1
                continue
            cat = category_for(p)
            dest_dir = folder / cat
            dest = _unique_dest(dest_dir / p.name)
            moves.append((p, dest, cat))
        except OSError:
            skipped += 1

    if not moves:
        return {"ok": True, "message": f"{folder.name} is already tidy — there are no loose files to sort there.", "data": {"folder": str(folder), "moved": 0, "skipped": skipped}}

    counts: dict[str, int] = {}
    for _p, _d, cat in moves:
        counts[cat] = counts.get(cat, 0) + 1
    summary = ", ".join(f"{v} {k.lower()}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))

    if dry_run:
        return {"ok": True, "message": f"Dry run: I would tidy {folder} by moving {len(moves)} file(s) into category folders ({summary}).", "data": {"folder": str(folder), "moved": 0, "planned": len(moves), "counts": counts, "dry_run": True, "sample": [[str(a), str(b)] for a, b, _ in moves[:8]]}}

    _sdk.emit_progress(f"Sorting {len(moves)} files in {folder.name}...")
    done: list[dict] = []
    errors = 0
    for src, dst, cat in moves:
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            # re-check to never overwrite
            if dst.exists():
                dst = _unique_dest(dst)
            shutil.move(str(src), str(dst))
            done.append({"src": str(src), "dst": str(dst), "category": cat})
        except Exception as exc:
            errors += 1
            print(f"[organize_folder] failed {src.name}: {exc}", flush=True)

    log_dir = Path(os.environ.get("JARVIS_ROOT") or _sdk.project_root()) / "logs" / "skills" / "folder_moves"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"moves_{time.strftime('%Y%m%d_%H%M%S')}.json"
    log_path.write_text(json.dumps({"folder": str(folder), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "moves": done}, ensure_ascii=False, indent=2), encoding="utf-8")

    msg = f"Tidied {folder.name}: moved {len(done)} file(s) into category folders ({summary})."
    if errors:
        msg += f" {errors} file(s) couldn't be moved (probably open in another program)."
    msg += " An undo log is saved, so every move can be reversed."
    return {"ok": True, "message": msg, "data": {"folder": str(folder), "moved": len(done), "errors": errors, "counts": counts, "undo_log": str(log_path)}}


if __name__ == "__main__":
    _sdk.main(run)
