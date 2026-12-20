# Web Research — how Jarvis does it

- Guard: requires `context.internet_permitted == True`; the agent only sets that
  after the user answers "Allow internet for this task?" with yes. Without it
  the skill refuses immediately.
- Question building: request + all answers, stripped of "Jarvis, search the web
  for…" phrasing; adds a focused/latest variant query for long or news queries.
- `WebResearcher.research(queries)` → `ddgs` search (region us-en, moderate
  safesearch) → rank results (official docs / reference sites first, skip
  binaries) → fetch top 4 pages (urllib, 900 KB cap, 15 s timeout) → HTML to
  text → cache under `logs/web_cache/`.
- Answer: local LLM (if available) writes 3–5 sentences from the excerpts and
  must mention sources; otherwise an extractive scorer picks keyword-rich
  sentences from the fetched pages.
- Output: spoken message + sources + full notes saved to
  `logs/web_cache/research/research_<timestamp>.md`.
- Search backends (config `learning.search_backend`): `ddgs` (default, no API
  key) or `wikipedia`; `none` disables search.
