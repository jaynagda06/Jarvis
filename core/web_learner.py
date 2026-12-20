"""
core/web_learner.py — Jarvis's self-learning engine.

Two pieces:

  WebResearcher
      Searches the web (ddgs — DuckDuckGo via the `ddgs` package, no API key),
      fetches pages, converts HTML to readable text, caches everything under
      logs/web_cache/ so repeat questions stay offline.  Refuses to touch the
      network unless `permitted=True` (the agent only sets that after the user
      explicitly answers "Allow internet for this task?").

  SkillLearner
      Given a task Jarvis has no skill for: researches the web, then either
        * with a local LLM: drafts a complete new skill (skill.yaml + NOTES.md
          + steps.py) as JSON, validates the code with an AST whitelist, saves
          it to skills/<slug>/ with kind: "learned"; or
        * without an LLM: saves the researched notes as a knowledge draft
          (kind: "knowledge") — readable, editable, and upgradeable later.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from core.util import domain_of, extract_json, shorten

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JarvisAssistant/1.0 (offline-first personal assistant)"
MAX_HTML_BYTES = 900_000

PREFERRED_DOMAINS = (
    "docs.python.org", "docs.blender.org", "pypi.org", "readthedocs.io", "github.com",
    "wikipedia.org", "learn.microsoft.com", "stackoverflow.com", "python.org",
    "numpy.org", "pillow.readthedocs.io", "openpyxl.readthedocs.io",
)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:20]


# ---------------------------------------------------------------------------
# HTML -> text
# ---------------------------------------------------------------------------
_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe", "canvas", "select", "button"}
_BLOCK_TAGS = {"p", "div", "section", "article", "main", "li", "ul", "ol", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "code", "blockquote", "br", "dt", "dd"}


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip += 1
            return
        if t == "title":
            self._in_title = True
        if t in ("h1", "h2", "h3", "h4") and not self._skip:
            self.parts.append("\n\n## ")
        elif t in _BLOCK_TAGS and not self._skip:
            self.parts.append("\n")
        elif t == "li" and not self._skip:
            self.parts.append("- ")
        elif t == "td" and not self._skip:
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if t == "title":
            self._in_title = False
        if t == "pre" and not self._skip:
            self.parts.append("\n")
        if t in ("p", "div", "h1", "h2", "h3", "h4", "tr", "table", "ul", "ol", "section") and not self._skip:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._skip:
            return
        if data.strip():
            self.parts.append(re.sub(r"[ \t\r\f\v]+", " ", data))


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, readable text) from an HTML document."""
    p = _HTMLText()
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        pass
    title = re.sub(r"\s+", " ", "".join(p.title_parts)).strip()
    text = "".join(p.parts)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"(?m)^\s*##\s*$", "", text)
    lines = [ln.strip() for ln in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return title, text


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------
@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    query: str = ""


@dataclass
class PageContent:
    url: str
    title: str = ""
    text: str = ""
    ok: bool = False
    error: str = ""
    cached: bool = False


@dataclass
class ResearchBundle:
    queries: list[str] = field(default_factory=list)
    results: list[SearchResult] = field(default_factory=list)
    pages: list[PageContent] = field(default_factory=list)
    notes_markdown: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.results or any(p.ok for p in self.pages))

    def sources(self) -> list[dict]:
        out: list[dict] = []
        seen = set()
        for p in self.pages:
            if p.ok and p.url not in seen:
                seen.add(p.url)
                out.append({"title": p.title or domain_of(p.url) or p.url, "url": p.url})
        for r in self.results:
            if r.url not in seen:
                seen.add(r.url)
                out.append({"title": r.title or r.url, "url": r.url})
        return out


# ---------------------------------------------------------------------------
# WebResearcher
# ---------------------------------------------------------------------------
class WebResearcher:
    """Internet research (search + fetch + readable notes), cached on disk."""

    def __init__(self, config: dict, permitted: bool = False, on_log: Optional[Callable[[str], None]] = None):
        self.config = config or {}
        lcfg = self.config.get("learning", {}) or {}
        self.permitted = bool(permitted)
        self.backend = str(lcfg.get("search_backend", "ddgs") or "ddgs").lower()
        self.max_results = int(lcfg.get("max_results_per_query", 6) or 6)
        self.max_pages = int(lcfg.get("max_pages", 4) or 4)
        self.max_page_chars = int(lcfg.get("max_page_chars", 7000) or 7000)
        self.timeout = float(lcfg.get("timeout_s", 15) or 15)
        self.search_ttl = float(lcfg.get("search_cache_hours", 24) or 24) * 3600
        self.page_ttl = float(lcfg.get("page_cache_days", 7) or 7) * 86400
        cache = lcfg.get("cache_dir") or str(_project_root() / "logs" / "web_cache")
        self.cache_dir = Path(cache)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._on_log = on_log or (lambda m: None)

    # -- permission -------------------------------------------------------
    def require_permission(self) -> None:
        if not self.permitted:
            raise PermissionError("Internet access has not been permitted for this task.")

    # -- search -----------------------------------------------------------
    def search(self, query: str, max_results: Optional[int] = None) -> list[SearchResult]:
        self.require_permission()
        query = re.sub(r"\s+", " ", str(query or "")).strip()
        if not query:
            return []
        n = int(max_results or self.max_results)
        cache_file = self.cache_dir / f"search_{self.backend}_{_sha1(query.lower())}.json"
        cached = self._read_cache(cache_file, self.search_ttl)
        if cached is not None:
            return [SearchResult(**r) for r in cached.get("results", [])][:n]

        results: list[SearchResult] = []
        err = ""
        if self.backend == "none":
            return []
        if self.backend == "wikipedia":
            results = self._search_wikipedia(query, n)
        else:
            try:
                results = self._search_ddgs(query, n)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
                self._on_log(f"[Web] search failed ({query!r}): {err}")
                results = []
        if results:
            self._write_cache(cache_file, {"query": query, "time": time.time(), "results": [r.__dict__ for r in results]})
        return results[:n]

    def _search_ddgs(self, query: str, n: int) -> list[SearchResult]:
        try:
            from ddgs import DDGS  # type: ignore
        except Exception:
            from duckduckgo_search import DDGS  # type: ignore

        def parse(raw) -> list[SearchResult]:
            out: list[SearchResult] = []
            for r in raw or []:
                url = str(r.get("href") or r.get("url") or r.get("link") or "").strip()
                # ddgs 9's Google engine returns relative redirect links (/go/v1/...)
                # that cannot be fetched — only keep real absolute URLs.
                if not url.startswith(("http://", "https://")):
                    continue
                out.append(SearchResult(
                    title=str(r.get("title") or domain_of(url) or url).strip(),
                    url=url,
                    snippet=str(r.get("body") or r.get("snippet") or "").strip(),
                    query=query,
                ))
            return out

        # ddgs 9.x is a metasearch aggregator: "auto" shuffles engines and the
        # Google engine yields unusable relative links. Prefer engines that
        # return absolute URLs, then fall back to "auto".
        lcfg = self.config.get("learning", {}) or {}
        preferred = str(lcfg.get("search_engines", "") or "bing,yahoo,duckduckgo,brave").strip()
        backends = [preferred, "auto"] if preferred and preferred.lower() != "auto" else ["auto"]
        last_exc: Optional[Exception] = None
        for backend in backends:
            for attempt in range(2):
                try:
                    try:
                        client = DDGS(timeout=int(self.timeout))
                    except TypeError:
                        client = DDGS()
                    try:
                        raw = client.text(query, region="us-en", safesearch="moderate", max_results=n, backend=backend)
                    except TypeError:
                        raw = client.text(query, region="us-en", safesearch="moderate", max_results=n)
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if attempt == 0:
                        time.sleep(0.6)
                    continue
                out = parse(raw)
                if out:
                    return out[:n]
                break  # engine answered but had no usable links — try next backend
        if last_exc is not None:
            raise last_exc
        return []

    def _search_wikipedia(self, query: str, n: int) -> list[SearchResult]:
        api = "https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
            "action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": n,
        })
        req = urllib.request.Request(api, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        out = []
        for item in (data.get("query", {}) or {}).get("search", []) or []:
            title = str(item.get("title", ""))
            url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
            snippet = re.sub(r"<[^>]+>", "", str(item.get("snippet", "")))
            out.append(SearchResult(title=title, url=url, snippet=snippet, query=query))
        return out

    # -- fetch ------------------------------------------------------------
    def fetch(self, url: str, max_chars: Optional[int] = None) -> PageContent:
        self.require_permission()
        url = str(url or "").strip()
        limit = int(max_chars or self.max_page_chars)
        if not url.startswith(("http://", "https://")):
            return PageContent(url=url, ok=False, error="not an http(s) url")
        cache_file = self.cache_dir / f"page_{_sha1(url)}.json"
        cached = self._read_cache(cache_file, self.page_ttl)
        if cached is not None and cached.get("text"):
            text = str(cached.get("text", ""))[:limit]
            return PageContent(url=url, title=str(cached.get("title", "")), text=text, ok=True, cached=True)
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.5",
                "Accept-Language": "en-US,en;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                ctype = str(resp.headers.get("Content-Type", "")).lower()
                raw = resp.read(MAX_HTML_BYTES)
                final_url = resp.geturl() or url
            charset = "utf-8"
            m = re.search(r"charset=([\w\-]+)", ctype)
            if m:
                charset = m.group(1)
            body = raw.decode(charset, "replace")
            if "json" in ctype:
                try:
                    pretty = json.dumps(json.loads(body), indent=1, ensure_ascii=False)
                    text, title = pretty[: limit * 2], ""
                except Exception:
                    text, title = body, ""
            elif "html" in ctype or "<html" in body[:500].lower() or "<body" in body[:2000].lower():
                title, text = html_to_text(body)
            else:
                # plain text / markdown
                title = ""
                text = body
            text = text.strip()
            if not text:
                return PageContent(url=final_url, title=title, ok=False, error="empty page")
            self._write_cache(cache_file, {"url": final_url, "title": title, "text": text, "time": time.time()})
            return PageContent(url=final_url, title=title, text=text[:limit], ok=True)
        except urllib.error.HTTPError as exc:
            return PageContent(url=url, ok=False, error=f"HTTP {exc.code}")
        except Exception as exc:  # noqa: BLE001
            return PageContent(url=url, ok=False, error=f"{type(exc).__name__}: {exc}")

    # -- research ---------------------------------------------------------
    def research(self, queries: list[str], max_pages: Optional[int] = None) -> ResearchBundle:
        self.require_permission()
        bundle = ResearchBundle(queries=list(queries))
        seen: set[str] = set()
        for q in queries:
            for r in self.search(q):
                if r.url not in seen:
                    seen.add(r.url)
                    bundle.results.append(r)
        if not bundle.results:
            bundle.error = "No web results — the search service may be unreachable right now."
            return bundle

        def rank(r: SearchResult) -> tuple[int, int]:
            dom = domain_of(r.url)
            pref = 0 if any(dom.endswith(d) for d in PREFERRED_DOMAINS) else 1
            bad = 1 if re.search(r"\.(pdf|zip|exe|msi|dmg)(\?|$)", r.url, re.I) else 0
            return (bad, pref)

        ranked = sorted(bundle.results, key=rank)
        want = int(max_pages or self.max_pages)
        attempts = 0
        for r in ranked:
            if sum(1 for p in bundle.pages if p.ok) >= want or attempts >= want + 4:
                break
            attempts += 1
            page = self.fetch(r.url)
            if page.ok and len(page.text) >= 120:
                bundle.pages.append(page)
            else:
                bundle.pages.append(page)
        bundle.notes_markdown = self.build_notes(bundle)
        return bundle

    def build_notes(self, bundle: ResearchBundle, max_total_chars: int = 9000) -> str:
        """Render a research bundle as a readable markdown knowledge note."""
        lines: list[str] = []
        per_page = max(700, max_total_chars // max(1, sum(1 for p in bundle.pages if p.ok)))
        used = 0
        for p in bundle.pages:
            if not p.ok or used >= max_total_chars:
                continue
            dom = domain_of(p.url)
            snippet = p.text[: min(per_page, max_total_chars - used)]
            # trim at a paragraph boundary
            if len(p.text) > len(snippet):
                cut = snippet.rfind("\n\n")
                if cut > len(snippet) * 0.5:
                    snippet = snippet[:cut]
            lines.append(f"## {p.title or dom}\n\nSource: {p.url}\n\n{snippet.strip()}\n")
            used += len(snippet)
        if not lines:
            for r in bundle.results[:6]:
                lines.append(f"## {r.title}\n\nSource: {r.url}\n\n{r.snippet}\n")
        return "\n".join(lines).strip()

    # -- cache ------------------------------------------------------------
    def _read_cache(self, path: Path, ttl: float) -> Optional[dict]:
        try:
            if not path.exists():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            if time.time() - float(data.get("time", 0)) > ttl:
                return None
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _write_cache(self, path: Path, data: dict) -> None:
        try:
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Skill code validation (learned skills)
# ---------------------------------------------------------------------------
FORBIDDEN_SKILL_NAMES = {"eval", "exec", "compile", "__import__", "globals", "locals", "vars", "breakpoint"}
FORBIDDEN_SKILL_MODULES = {"os", "subprocess", "shutil", "ctypes", "socket", "urllib", "http", "requests", "ftplib", "smtplib", "telnetlib", "importlib", "pickle", "marshal", "winreg", "multiprocessing", "pty", "webbrowser", "builtins", "signal", "concurrent", "asyncio", "ssl", "glob"}
FORBIDDEN_SKILL_ATTRS = {"system", "popen", "spawn", "execv", "execve", "execl", "rmtree", "unlink", "kill", "fork", "startfile"}


def validate_skill_code(code: str) -> tuple[bool, str]:
    """AST whitelist for LLM-generated skills/blender scripts."""
    if not isinstance(code, str) or len(code.strip()) < 60:
        return False, "code too short"
    if len(code) > 40_000:
        return False, "code too long"
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"syntax error: {exc}"
    has_run = False
    has_sdk = False
    has_main_call = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "run":
            has_run = True
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if alias.name == "_sdk":
                    has_sdk = True
                if top in FORBIDDEN_SKILL_MODULES:
                    return False, f"forbidden import: {top}"
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in FORBIDDEN_SKILL_MODULES:
                return False, f"forbidden import: {top}"
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_SKILL_NAMES:
            return False, f"forbidden name: {node.id}"
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_SKILL_ATTRS:
            return False, f"forbidden call: .{node.attr}"
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "main":
                has_main_call = True
            if isinstance(fn, ast.Attribute) and fn.attr == "main":
                has_main_call = True
    if not has_run:
        return False, "missing def run(inp)"
    if not has_sdk:
        return False, "missing import _sdk"
    if not has_main_call:
        return False, "missing _sdk.main(run) entry call"
    return True, "ok"


# ---------------------------------------------------------------------------
# SkillLearner
# ---------------------------------------------------------------------------
@dataclass
class LearnResult:
    ok: bool
    kind: str = "knowledge"            # learned | knowledge | failed
    skill: Any = None
    message: str = ""
    notes_path: str = ""
    sources: list = field(default_factory=list)
    bundle: Optional[ResearchBundle] = None
    error: str = ""


LEARN_SYSTEM_PROMPT = (
    "You are Jarvis's skill author. Jarvis is a local Windows 11 Python 3.14 assistant. "
    "You are given web research notes and must turn them into a reusable skill OR a knowledge note. "
    "Reply with ONE JSON object only, no markdown fence, with these keys:\n"
    '  "name": short skill name, "slug": snake_case id, "description": one sentence, '
    '"triggers": [3-8 lowercase phrases a user might say], "keywords": [3-8 topic words], '
    '"questions": [2-4 clarifying questions Jarvis should ask before doing this task], '
    '"plan_steps": [2-5 short plan steps], "requires_internet": false, '
    '"notes_markdown": concise how-to notes in markdown citing the sources, '
    '"code": either a complete Python skill module string or null.\n'
    "CODE RULES (only if the task can be done reliably with local Python on Windows):\n"
    "  - starts with `import _sdk` (helper SDK: _sdk.answer_text(inp), _sdk.find_in_text(patterns, text), "
    "_sdk.wants_yes(text), _sdk.load_config(), _sdk.emit_progress(text), _sdk.find_blender(config), _sdk.run_blender(...)).\n"
    "  - defines `def run(inp):` where inp = {'request': str, 'answers': {question: answer, 'raw': text}, 'context': {...}} "
    "and returns {'ok': bool, 'message': str, 'data': dict}.\n"
    "  - ends with `if __name__ == \"__main__\": _sdk.main(run)`.\n"
    "  - imports only Python standard library modules that are clearly relevant (math, re, json, csv, datetime, pathlib, "
    "collections, statistics, random, string, textwrap, decimal, fractions, itertools, base64, hashlib, zipfile).\n"
    "  - NEVER import or call os.system/subprocess/ctypes/socket/urllib/requests/eval/exec/shutil.rmtree; no network code; "
    "no deleting files; do not invent non-existent APIs. Derive logic from the research notes.\n"
    "  - if unsure, set \"code\" to null — a knowledge note is better than broken code."
)


class SkillLearner:
    def __init__(self, config: dict, library, brain=None, researcher: Optional[WebResearcher] = None,
                 on_log: Optional[Callable[[str], None]] = None):
        self.config = config or {}
        self.library = library
        self.brain = brain
        self.researcher = researcher
        self._on_log = on_log or (lambda m: None)
        lcfg = self.config.get("learning", {}) or {}
        self.enabled = bool(lcfg.get("enabled", True))
        learn_dir = self.researcher.cache_dir / "learned" if self.researcher else (_project_root() / "logs" / "web_cache" / "learned")
        learn_dir.mkdir(parents=True, exist_ok=True)
        self.learn_dir = learn_dir

    # -- query planning ---------------------------------------------------
    @staticmethod
    def clean_request(request: str) -> str:
        t = re.sub(r"\s+", " ", str(request or "")).strip()
        t = re.sub(r"(?i)^(hey\s+|ok\s+|okay\s+)?jarvis[\s,:-]*", "", t)
        t = re.sub(r"(?i)^(please\s+|kindly\s+|can you\s+|could you\s+|would you\s+|i want you to\s+|i need you to\s+|help me(?: to)?\s+|i want to\s+)", "", t)
        t = re.sub(r"(?i)^(how (?:do|can|would) (?:i|you|one)\s+|how to\s+)", "", t)
        return t.strip(" ?.!") or str(request or "").strip()

    def plan_queries(self, request: str) -> list[str]:
        core = self.clean_request(request)
        low = core.lower()
        q: list[str] = []

        # object for "design/build a 3D model of a pencil"
        m = re.search(r"(?:model|design|make|create|build|draw|render)\s+(?:of\s+)?(?:a|an|the)?\s*([a-z0-9 ]{2,30})", low)
        obj = (m.group(1).strip() if m else "").split(" in ")[0].strip()

        if re.search(r"\b(blender|bpy|3d model|3d design|3d print|render)\b", low):
            q.append(f"blender python bpy script create {obj or '3d model'} programmatically tutorial")
            q.append(f"site:docs.blender.org python api primitive mesh {obj or 'objects'}")
            q.append("blender python api basic mesh objects materials modifiers")
        elif re.search(r"\b(excel|spreadsheet|xlsx|csv)\b", low):
            q.extend([f"python openpyxl {core}", "openpyxl create workbook formatting tutorial"])
        elif re.search(r"\b(pdf)\b", low):
            q.extend([f"python pdf {core}", "pypdf vs pdfplumber extract text tables tutorial"])
        elif re.search(r"\b(image|photo|picture|thumbnail|resize|screenshot)\b", low):
            q.extend([f"python pillow {core}", "pillow image resize crop filter tutorial"])
        elif re.search(r"\b(word|docx|document report)\b", low):
            q.extend([f"python-docx {core}", "python-docx create document headings tables tutorial"])
        elif re.search(r"\b(email|mail|smtp|imap)\b", low):
            q.extend([f"python {core} smtplib imaplib", "python send read email imap smtplib tutorial"])
        elif re.search(r"\b(website|web app|http server|api)\b", low):
            q.extend([f"python http.server flask {core}", "python http.server serve files tutorial"])
        elif re.search(r"\b(remind|reminder|alarm|timer|schedule)\b", low):
            q.extend([f"windows {core} scheduler python", "python schedule reminder windows toast notification"])
        else:
            q.append(f"{core} how to")
            q.append(f"{core} python tutorial example")
            if obj:
                q.append(f"{obj} {core}")
        # de-dup + keep 3 queries
        out: list[str] = []
        for item in q:
            item = re.sub(r"\s+", " ", item).strip()
            if item and item.lower() not in [x.lower() for x in out]:
                out.append(item)
        return out[:3]

    # -- knowledge formatting --------------------------------------------
    def _knowledge_notes(self, request: str, core: str, bundle: ResearchBundle) -> str:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        lines = [
            f"# {core[:80]} — research notes",
            "",
            f"_Learned by Jarvis on {stamp} from live web sources. Knowledge draft (no executable steps yet)._",
            "",
            "## Summary",
            "",
        ]
        # Short summary from snippets (extractive)
        for r in bundle.results[:5]:
            snip = shorten(r.snippet, 240)
            if snip:
                lines.append(f"- **{r.title}** — {snip}")
        lines.append("")
        lines.append("## Sources")
        lines.append("")
        for s in bundle.sources():
            lines.append(f"- [{s['title']}]({s['url']})")
        lines.append("")
        body = bundle.notes_markdown
        if body:
            lines.append("## Detailed notes")
            lines.append("")
            lines.append(body)
            lines.append("")
        lines.append("## How to make this executable")
        lines.append("")
        lines.append("1. Install a local LLM backend (see README) or open `skills/%SLUG%/steps.py` and add: "
                     "`import _sdk`, `def run(inp): ... return {'ok': True, 'message': ..., 'data': ...}`, `_sdk.main(run)`.")
        lines.append("2. Delete `kind: knowledge` / set `kind: learned` in `skill.yaml`. Jarvis will then run it in the confirm step.")
        return "\n".join(lines)

    @staticmethod
    def _summarize_knowledge(notes: str, max_chars: int = 520) -> str:
        """Extract a short spoken summary from markdown notes."""
        body = notes
        body = re.sub(r"```.*?```", " ", body, flags=re.S)
        body = re.sub(r"(?m)^\s*_.*?_\s*$", "", body)                     # italic preamble lines
        body = re.sub(r"(?m)^\s*#{1,6}\s.*$", "", body)                     # headings
        body = re.sub(r"(?m)^\s*\|\s*.*$", "", body)
        body = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", body)
        body = re.sub(r"[*_`]", "", body)
        body = re.sub(r"(?m)^\s*(?:[-•]|\d+\.)\s+", "", body)
        body = re.sub(r"\s+", " ", body).strip()
        if len(body) <= max_chars:
            return body
        cut = body[:max_chars]
        idx = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        return (cut[: idx + 1] if idx > max_chars * 0.4 else cut.rsplit(" ", 1)[0] + "...").strip()

    # -- learn ------------------------------------------------------------
    def learn(self, request: str, answers_text: str = "", on_progress: Optional[Callable[[str], None]] = None) -> LearnResult:
        def prog(msg: str) -> None:
            if on_progress:
                try:
                    on_progress(msg)
                except Exception:
                    pass

        if not self.enabled:
            return LearnResult(False, "failed", error="Self-learning is disabled in config.yaml (learning.enabled).")
        if self.researcher is None:
            return LearnResult(False, "failed", error="Web researcher is not configured.")
        try:
            self.researcher.require_permission()
        except PermissionError as exc:
            return LearnResult(False, "failed", error=str(exc))

        core = self.clean_request(request)
        queries = self.plan_queries(request)
        self._on_log(f"[Learn] Researching: {queries}")
        self.library.reload()
        slug = self.library.unique_slug(core if len(core) <= 36 else "skill_" + "_".join(core.split()[:4]))
        notes_path = self.learn_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{slug}.md"

        prog("Researching the web for how to do this...")
        try:
            bundle = self.researcher.research(queries)
        except PermissionError as exc:
            return LearnResult(False, "failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return LearnResult(False, "failed", error=f"Web research failed: {exc}")
        if not bundle.ok:
            return LearnResult(False, "failed", error=bundle.error or "No usable results found on the web.", bundle=bundle)

        sources = bundle.sources()[:8]
        notes = self._knowledge_notes(request, core, bundle)
        meta: dict = {
            "slug": slug,
            "name": core[:48].strip().capitalize() or "Learned Skill",
            "description": f"Learned from the web: {shorten(core, 140)}",
            "kind": "knowledge",
            "author": "jarvis (self-learned)",
            "learned_at": datetime.now().isoformat(timespec="seconds"),
            "triggers": [],
            "keywords": [w for w in re.findall(r"[a-z0-9]{3,}", core.lower()) if w not in {"the", "and", "for", "with", "this", "that", "from", "into"}][:8],
            "questions": [],
            "plan_steps": [],
            "requires_internet": False,
            "sources": sources,
            "entrypoint": "",
        }
        code: Optional[str] = None

        # LLM synthesis (only when a local model is available)
        if self.brain is not None and getattr(self.brain, "available", False):
            prog("Studying the sources and drafting a skill...")
            research_text = bundle.notes_markdown[:6500]
            snippets = "\n".join(f"- {r.title}: {shorten(r.snippet, 180)}" for r in bundle.results[:8])
            user_msg = (
                f"User request: {request}\nUser's clarifying answers:\n{answers_text[:1200]}\n\n"
                f"Web search snippets:\n{snippets}\n\nResearch notes:\n{research_text}\n\n"
                "Produce the JSON skill object now."
            )
            try:
                raw = self.brain.chat([{"role": "user", "content": user_msg}], system=LEARN_SYSTEM_PROMPT,
                                      max_new_tokens=1300, temperature=0.2)
            except Exception as exc:  # noqa: BLE001
                raw = None
                self._on_log(f"[Learn] LLM synthesis failed: {exc}")
            data = extract_json(raw) if raw else None
            if isinstance(data, dict):
                draft_code = data.get("code")
                llm_notes = str(data.get("notes_markdown") or "").strip()
                built_ok = False
                if isinstance(draft_code, str) and draft_code.strip():
                    draft_code = re.sub(r"^```(?:python)?\s*|\s*```$", "", draft_code.strip(), flags=re.I)
                    ok, why = validate_skill_code(draft_code)
                    if ok:
                        try:
                            compile(draft_code, f"<skill {slug}>", "exec")
                        except SyntaxError as exc:
                            ok, why = False, f"syntax error: {exc}"
                    if ok:
                        code = draft_code
                        built_ok = True
                    else:
                        self._on_log(f"[Learn] Draft skill code rejected: {why}")
                if llm_notes:
                    notes = (f"# {core} — learned skill\n\n_Learned by Jarvis on {datetime.now().strftime('%Y-%m-%d %H:%M')} "
                             f"from live web sources._\n\n## How-to notes\n\n{llm_notes}\n\n## Sources\n\n"
                             + "\n".join(f"- [{s['title']}]({s['url']})" for s in sources) + "\n\n## Research excerpts\n\n"
                             + bundle.notes_markdown)
                for key in ("name", "description"):
                    if isinstance(data.get(key), str) and data[key].strip():
                        meta[key] = data[key].strip()[:160]
                for key in ("triggers", "keywords", "questions", "plan_steps"):
                    vals = data.get(key)
                    if isinstance(vals, list):
                        cleaned = [str(v).strip() for v in vals if str(v).strip()]
                        if cleaned:
                            meta[key] = cleaned[:10]
                if isinstance(data.get("requires_internet"), bool):
                    meta["requires_internet"] = data["requires_internet"]
                if not meta["triggers"]:
                    meta["triggers"] = [core.lower()] if len(core) >= 4 else []
                if built_ok:
                    meta["kind"] = "learned"
                    meta["plan_steps"] = meta.get("plan_steps") or [f"Run the learned skill: {meta['name']}"]
                else:
                    meta["kind"] = "knowledge"
                    meta["entrypoint"] = ""
            else:
                self._on_log("[Learn] LLM reply did not contain valid JSON — saving knowledge draft instead.")

        if code is None:
            meta["kind"] = "knowledge"
            meta["entrypoint"] = ""
            # make the draft findable by topic words
            if not meta["triggers"]:
                meta["triggers"] = [core.lower()] if len(core) >= 4 else []
            meta["plan_steps"] = [f"Share the researched notes on: {shorten(core, 80)}"]

        # save NOTES.md (knowledge notes) separately from the on-disk skill folder via library.save_skill
        try:
            notes_path.write_text(notes, encoding="utf-8")
        except Exception:
            pass
        try:
            final_meta = {k: v for k, v in meta.items() if k not in ("entrypoint",)}
            skill = self.library.save_skill(final_meta, notes=notes, code=code)
        except Exception as exc:  # noqa: BLE001
            return LearnResult(False, "failed", error=f"Could not save the skill: {exc}", bundle=bundle)

        self._save_learning_log(request, core, skill, sources, bundle)
        kind = skill.kind
        summary = self._summarize_knowledge(notes)
        if kind == "learned" and skill.runnable:
            msg = f"I researched this online and saved a new runnable skill '{skill.name}' in skills/{skill.slug}/ (version {skill.version})."
        else:
            msg = (f"I researched this online and saved what I learned as a knowledge draft '{skill.name}' in skills/{skill.slug}/. "
                   f"Here is the gist: {summary}")
        return LearnResult(True, kind, skill=skill, message=msg, notes_path=str(notes_path), sources=sources, bundle=bundle)

    def _save_learning_log(self, request: str, core: str, skill, sources: list, bundle: ResearchBundle) -> None:
        try:
            log_path = self.researcher.cache_dir / "learning_log.jsonl" if self.researcher else None
            if log_path is None:
                return
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "time": datetime.now().isoformat(timespec="seconds"),
                    "request": request,
                    "slug": skill.slug,
                    "kind": skill.kind,
                    "queries": bundle.queries,
                    "sources": [s.get("url") for s in sources][:6],
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass

    # -- re-teach an existing skill (when a run failed) -------------------
    def improve(self, skill, request: str, failure: str, answers_text: str = "",
                on_progress: Optional[Callable[[str], None]] = None) -> LearnResult:
        """Research a failure and update the skill's notes (and code if learned & LLM available)."""
        if self.researcher is None or not getattr(self.researcher, "permitted", False):
            return LearnResult(False, "failed", error="Internet permission not granted for self-repair research.")
        core = self.clean_request(request)
        queries = [f"{core} error {shorten(failure, 80)} fix", f"{core} python troubleshooting"] + self.plan_queries(request)[:1]
        if on_progress:
            on_progress("That didn't go to plan — researching the error to learn from it...")
        try:
            bundle = self.researcher.research(queries, max_pages=3)
        except Exception as exc:  # noqa: BLE001
            return LearnResult(False, "failed", error=str(exc))
        if not bundle.ok:
            return LearnResult(False, "failed", error=bundle.error or "Research returned nothing.")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        extra = [
            "", f"## Learned from a failure ({stamp})", "",
            f"- Request: {request}",
            f"- What went wrong: {shorten(failure, 300)}",
            "", bundle.notes_markdown, "",
            "### Sources", "",
        ] + [f"- [{s['title']}]({s['url']})" for s in bundle.sources()[:6]]
        notes = (skill.notes or "") + "\n" + "\n".join(extra)
        meta = skill.to_meta()
        meta["sources"] = (list(skill.sources or []) + [s for s in bundle.sources() if s not in (skill.sources or [])])[:10]
        updated = self.library.save_skill(meta, notes=notes, code=None, bump=True)
        self._save_learning_log(request, core, updated, bundle.sources()[:6], bundle)
        return LearnResult(True, updated.kind, skill=updated, message=f"Updated the notes for '{updated.name}' (version {updated.version}).",
                           sources=bundle.sources()[:6], bundle=bundle)
