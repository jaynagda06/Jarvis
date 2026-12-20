"""
core/util.py — small shared helpers (text cleanup, JSON extraction, language).
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")

_HINGLISH_MARKERS = {
    "karo", "kro", "kar", "karna", "kijiye", "karo na", "banao", "bana", "banaao",
    "banaa", "bhejo", "bhej", "dikhao", "dikha", "batao", "bata", "chahiye",
    "mujhe", "mera", "meri", "hindi", "haan", "nahi", "nahin", "kya", "kaise",
    "kholo", "khol", "chalao", "chala", "likho", "likh", "samjho", "samjhao",
    "acha", "accha", "theek", "thik", "matlab", "bilkul", "suno", "chhodo",
    "jaldi", "abhi", "phir", "fir", "wala", "wali", "wale", "kaisa", "kaisi",
}


def detect_language(text: str) -> str:
    """Return "hi" (Devanagari), "hinglish" (Roman Hindi), or "en"."""
    t = str(text or "")
    if _DEVANAGARI.search(t):
        return "hi"
    words = set(re.findall(r"[a-zA-Z]+", t.lower()))
    if len(words & _HINGLISH_MARKERS) >= 2:
        return "hinglish"
    return "en"


def clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")
_URL_RE = re.compile(r"https?://\S+")


def clean_for_speech(text: str) -> str:
    """Strip markdown/emoji/URLs so the TTS reads like natural speech."""
    t = str(text or "")
    t = re.sub(r"```.*?```", " [code omitted] ", t, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = _URL_RE.sub(" a link ", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)
    t = re.sub(r"^\s*[-*•]\s+", "", t, flags=re.M)
    t = re.sub(r"^\s*\d{1,2}[\.\)]\s*", "", t, flags=re.M)
    t = t.replace("*", "").replace("_", " ").replace("#", "").replace("~", "")
    t = _EMOJI_RE.sub("", t)
    t = t.replace("→", " to ").replace("…", "...").replace("—", ", ").replace("–", ", ")
    t = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def sanitize_for_speech(text: str, max_chars: int = 700) -> str:
    """Like clean_for_speech but trimmed at a sentence boundary."""
    t = clean_for_speech(text)
    if len(t) <= max_chars:
        return t
    cut = t[:max_chars]
    for sep in (". ", "! ", "? ", "; "):
        idx = cut.rfind(sep)
        if idx > max_chars * 0.5:
            return cut[: idx + 1].strip()
    return cut.rsplit(" ", 1)[0].strip() + "..."


def extract_json(text: str) -> Optional[Any]:
    """Best-effort extraction of a JSON object/array from LLM output."""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    # strip code fences
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, flags=re.S | re.I)
    if fence:
        s = fence.group(1).strip()
    try:
        return json.loads(s)
    except Exception:
        pass
    # find the outermost {...} or [...]
    for opener, closer in (("{", "}"), ("[", "]")):
        start = s.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    chunk = s[start : i + 1]
                    try:
                        return json.loads(chunk)
                    except Exception:
                        break
    return None


def shorten(text: str, n: int = 160) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(t) <= n:
        return t
    return t[: max(0, n - 1)].rstrip() + "…"


def domain_of(url: str) -> str:
    m = re.match(r"https?://([^/:]+)", str(url or ""))
    if not m:
        return ""
    return m.group(1).lower().replace("www.", "")
