# Skills folder

Every capability Jarvis has is a folder here. Built-in skills and skills
Jarvis learns from the web live side by side, so you can read, edit or delete
any of them.

```
skills/
├── _sdk.py            # helper SDK imported by every steps.py (import _sdk)
├── built-in or learned skill folder, e.g. blender_model/
│   ├── skill.yaml     # metadata: name, triggers, keywords, questions, plan_steps, kind
│   ├── NOTES.md       # what Jarvis knows / learned (markdown, editable)
│   └── steps.py       # executable entry point: def run(inp) -> {"ok", "message", "data"}
└── README.md
```

## skill.yaml fields
| Field | Meaning |
|-------|---------|
| `slug` | folder-safe id (lowercase, underscores) |
| `name`, `description` | shown in plans and answers |
| `kind` | `builtin`, `learned` (LLM-written, runnable) or `knowledge` (notes only, not runnable) |
| `triggers` | phrases that match a request (weighted highest) |
| `keywords` | single words that add to the match score |
| `questions` | cross-questions asked before the task (2–5 total) |
| `plan_steps` | the draft plan shown for confirmation |
| `requires_internet` | if true, Jarvis asks "Allow internet for this task?" before running |
| `sources` | links used when learning the skill |
| `stats` | usage counters maintained automatically (`uses`, `successes`, `last_result`…) |

Matching: a skill is chosen when its score is ≥ 3.5 (trigger phrase = 4 + 0.75
per extra word, keyword = 1.2, slug word = 0.6; a leading "open/launch" favours
`open_app`; an explicit "search / research online" favours `web_research`).
If nothing matches, Jarvis offers to research the task online and learn a new
skill (saved as `kind: learned` with a local LLM, otherwise `kind: knowledge`).

## Writing a steps.py
```python
import _sdk

def run(inp):
    # inp = {"request": str, "answers": {question: answer, ..., "raw": str}, "context": {...}}
    text = _sdk.answer_text(inp)              # request + all answers
    _sdk.emit_progress("Working on it...")    # one-line update in the capsule
    yes = _sdk.wants_yes(inp["answers"].get("raw", ""))
    return {"ok": True, "message": "Done, sir.", "data": {"anything": "useful"}}

if __name__ == "__main__":
    _sdk.main(run)
```
`_sdk.load_config()` returns the effective config (including runtime
overrides). `_sdk.find_blender()` / `_sdk.run_blender()` help with Blender.
Skills run in a subprocess (`python -u steps.py`) with a timeout; stdout lines
starting with `@@jarvis {json}` carry progress and the final result (the SDK
emits those for you). `context` may include `dry_run` (write only) and
`internet_permitted` (true only after the user answered yes to the internet
prompt for that task).

## Self-learning
- Ask for something no skill covers → Jarvis asks to allow internet → searches
  the web (`ddgs`, cached in `logs/web_cache/`) → reads the top pages → saves a
  new folder here.
- With a local LLM, generated `steps.py` code is validated by AST first: it
  must `import _sdk`, define `run(inp)` and call `_sdk.main(run)`; dangerous
  modules (`os`, `subprocess`, `socket`, `urllib`, `ctypes`, …) and names
  (`eval`, `exec`, `__import__`, …) are rejected.
- Without an LLM (or if the code is rejected) the skill is a `knowledge` draft:
  `NOTES.md` holds the researched steps, Jarvis summarises it aloud, and the
  skill is not executed until someone adds `steps.py` (or an LLM is installed
  and you ask again).
- `skills/` is plain text — edit any skill, fix its notes, add triggers, or
  delete a learned skill folder to make Jarvis forget it.
- Usage logs: `logs/skills/usage.jsonl` and per-run folders in
  `logs/skills/<skill>_<timestamp>/` (`input.json`, `run.log`, `output.json`).
- Environment a skill receives: `JARVIS_CONFIG_JSON` points at a JSON snapshot
  of the effective config for the run (`logs/skills/<run_id>/config.json`);
  `_sdk.load_config()` reads it first, so runtime overrides reach `steps.py`.

## Running & testing
- Start Jarvis with `py -3 main.py`, then press `Ctrl+Alt+J` (configurable:
  `ui.hotkey`) or right-click the capsule → *Type a command…* to type a request.
- One-time voice model: `py -3 tools/setup_voice.py`; STT model:
  `py -3 tools/setup_stt.py`.
- Scripted end-to-end checks: `py -3 tools/demo_flow.py` (offline scenarios) and
  `py -3 tools/demo_flow.py --live-web` (adds real web research + knowledge
  drafts). They write temporary skills/caches under the system temp folder, so
  your real `skills/` folders stay untouched (only `stats:` counters change).
