"""
skills/web_research/steps.py — search the web and answer a question.

Requires context.internet_permitted == True (the agent sets this only after
the user explicitly approved internet access for the task).
Saves the notes under logs/web_cache/research/ and returns a short summary,
the cited sources and the notes path.
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import _sdk

ROOT = Path(os.environ.get("JARVIS_ROOT") or _sdk.project_root())
sys.path.insert(0, str(ROOT))


def _extract_question(inp: dict) -> str:
    """The question to search for: the user's request only.

    Clarifying answers are preferences (summary length, source style, whether
    to save notes) and must not be appended to the query — appending them
    turned "search the web for what Blender is used for" into a kitchen
    appliance search. Answers are only used as a fallback when the request
    itself is empty.
    """
    request = re.sub(r"\s+", " ", str(inp.get("request") or "")).strip()
    if request:
        return request
    answers = inp.get("answers") or {}
    parts: list[str] = []
    if isinstance(answers, dict):
        for q, a in answers.items():
            if isinstance(a, str) and q != "raw" and a.strip():
                parts.append(a.strip())
    return " ".join(parts).strip()


def _queries(question: str) -> list[str]:
    q = re.sub(r"\s+", " ", question).strip(" ?.!")
    q = re.sub(r"(?i)^(hey |ok |okay )?jarvis[\s,:-]*", "", q)
    q = re.sub(r"(?i)^(please\s+)?(can you\s+|could you\s+)?(search( the web)? for|look up|google|research|find out about|find|tell me about)\s+", "", q)
    q = q.strip(" ?.!")
    if not q:
        return []
    words = q.split()
    queries = [q]
    # add a recency-toned query for news-ish requests
    if re.search(r"\b(latest|news|today|current|now|2025|2026|price|weather)\b", q, re.I) and len(words) > 2:
        queries.append(" ".join(words[:10]) + " latest")
    # add a focused keyword query if the first is long
    if len(words) > 7:
        queries.append(" ".join(words[:7]))
    out = []
    for x in queries:
        if x.lower() not in [y.lower() for y in out]:
            out.append(x)
    return out[:2]


def _extractive_answer(question: str, pages, results, limit: int = 480) -> str:
    """Build a short answer without an LLM: pick informative sentences.

    Every page contributes its best sentences in round-robin order (most
    relevant page first), so one long verbose page cannot dominate the answer.
    """
    kws = [w for w in re.findall(r"[a-z0-9]{4,}", question.lower()) if w not in {
        "what", "which", "where", "when", "about", "please", "search", "research", "online", "internet",
        "latest", "would", "could", "should", "there", "their", "these", "those", "that", "this", "with",
        "from", "have", "does", "tell", "find", "look", "current", "today"}]

    def page_relevance(p) -> float:
        head = ((p.title or "") + " " + (p.url or "")).lower()
        body = (p.text or "").lower()
        return 2.0 * sum(1 for kw in kws if kw in head) + sum(1 for kw in set(kws) if kw in body)

    ok_pages = sorted([p for p in pages if p.ok], key=page_relevance, reverse=True)
    per_page: list[list[str]] = []
    for p in ok_pages:
        text = re.sub(r"\s+", " ", p.text or " ")
        sents: list[tuple[float, str]] = []
        for sent in re.split(r"(?<=[.!?])\s+", text):
            s = sent.strip()
            if not (40 <= len(s) <= 320):
                continue
            if s.startswith(("- ", "|", "#")) or "cookie" in s.lower() or "javascript" in s.lower():
                continue
            low = s.lower()
            score = sum(1.0 for kw in kws if kw in low)
            if score <= 0:
                continue
            score += 0.25 * min(1, 1.0 / (1 + abs(len(s) - 140) / 140.0))
            sents.append((score, s))
        sents.sort(key=lambda t: -t[0])
        per_page.append([s for _sc, s in sents[:6]])

    picked: list[str] = []
    seen: set[str] = set()
    total = 0
    round_idx = 0
    while total < limit and round_idx < 6 and any(len(s) > round_idx for s in per_page):
        for sents in per_page:
            if len(sents) <= round_idx or total >= limit:
                continue
            s = sents[round_idx]
            key = s[:60].lower()
            if key in seen:
                continue
            seen.add(key)
            picked.append(s)
            total += len(s)
        round_idx += 1
    if not picked:
        for r in results[:3]:
            if r.snippet:
                picked.append(r.snippet.rstrip(".") + ".")
        if not picked:
            return ""
    answer = " ".join(picked)
    if len(answer) > limit + 160:
        answer = answer[: limit + 160].rsplit(" ", 1)[0] + "..."
    return answer.strip()


def run(inp: dict) -> dict:
    config = _sdk.load_config()
    ctx = inp.get("context") or {}
    from core.brain import JarvisBrain
    from core.util import extract_json, sanitize_for_speech
    from core.web_learner import WebResearcher

    permitted = bool(ctx.get("internet_permitted"))
    if not permitted:
        return {"ok": False, "message": "Internet access hasn't been approved for this task, so I haven't searched anything.", "data": {"needs_internet": True}}

    question = _extract_question(inp)
    queries = _queries(question)
    if not queries:
        return {"ok": False, "message": "What would you like me to search for, sir?", "data": {}}

    researcher = WebResearcher(config, permitted=True)
    _sdk.emit_progress("Searching the web...")
    try:
        bundle = researcher.research(queries, max_pages=int(ctx.get("max_pages", 4) or 4))
    except PermissionError as exc:
        return {"ok": False, "message": f"Internet access is not allowed: {exc}", "data": {"needs_internet": True}}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"The web search failed: {exc}", "data": {"queries": queries}}

    if not bundle.ok:
        return {"ok": False, "message": bundle.error or "I couldn't find anything useful online — the search service may be unreachable right now.", "data": {"queries": queries}}

    sources = bundle.sources()
    answer = ""
    # Prefer the local LLM to synthesize the answer from the fetched pages
    brain = JarvisBrain(config)
    if brain.available:
        _sdk.emit_progress("Reading the sources...")
        snippets = "\n".join(f"- {r.title}: {r.snippet}" for r in bundle.results[:8])
        src_list = "\n".join(f"- {s['title']} ({s['url']})" for s in sources[:8])
        try:
            answer = brain.chat(
                [{"role": "user", "content": (
                    f"Question: {question}\n\nSearch results:\n{snippets}\n\nSources:\n{src_list}\n\n"
                    f"Page excerpts:\n{bundle.notes_markdown[:5000]}\n\n"
                    "Answer the question for the user in 3-5 clear sentences based ONLY on these sources. "
                    "Mention the source names. If the sources do not answer it, say so plainly."
                )}],
                system="You are Jarvis, a precise British AI butler. Give a short factual answer from the provided web research only. Mention source names like (Wikipedia) inline. No markdown, no lists, plain sentences.",
                max_new_tokens=260, temperature=0.25,
            ) or ""
            answer = sanitize_for_speech(answer, 800)
        except Exception:
            answer = ""
    if not answer:
        answer = _extractive_answer(question, bundle.pages, bundle.results)
    if not answer:
        answer = "I found some pages but couldn't extract a clear answer from them."

    notes_dir = researcher.cache_dir / "research"
    notes_dir.mkdir(parents=True, exist_ok=True)
    notes_path = notes_dir / f"research_{time.strftime('%Y%m%d_%H%M%S')}.md"
    try:
        src_md = "\n".join(f"- [{s['title']}]({s['url']})" for s in sources[:10])
        notes_path.write_text(f"# Research: {question}\n\n## Answer\n\n{answer}\n\n## Sources\n\n{src_md}\n\n## Notes\n\n{bundle.notes_markdown}\n", encoding="utf-8")
    except Exception:
        pass

    top = [s["title"] for s in sources[:3]]
    message = f"{answer} Sources: {', '.join(top)}."
    return {
        "ok": True,
        "message": message,
        "data": {"answer": answer, "sources": sources[:8], "queries": queries, "notes_path": str(notes_path), "pages_read": sum(1 for p in bundle.pages if p.ok)},
    }


if __name__ == "__main__":
    _sdk.main(run)
