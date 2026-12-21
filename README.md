# Jarvis — Offline Personal AI Butler for Windows

Jarvis is a local, privacy-first voice/typed assistant with a holographic
golden JARVIS capsule on your desktop. It asks 2–5 clarifying cross-questions
before **every** task, refuses to assume unless you say "assume it yourself",
asks permission before touching the internet, and learns new skills from the
web when it doesn't know how to do something yet.

## Quick start

**Easiest way (no console window):** double-click **`Jarvis.exe`** in
`D:\Projects\Jarvis` (or make a desktop shortcut to it). It starts Jarvis with
the same capsule, voice and `Ctrl+Alt+J` hotkey; right-click the capsule →
**Quit Jarvis** to stop it. Console output is saved to `logs\jarvis_console.log`.
Run the one-time setup below first if you have not already installed the
dependencies, voice and STT model.

```powershell
cd D:\Projects\Jarvis
py -3 -m pip install -r requirements.txt
py -3 tools/setup_voice.py        # JARVIS voice, one-time download (~109 MB)
py -3 tools/setup_stt.py          # offline speech-to-text model, one-time (optional)
py -3 tools/setup_wake.py         # "Hey Jarvis" wake-word model, one-time (~6 MB)
py -3 main.py                     # or just double-click Jarvis.exe
```

`Jarvis.exe` is a tiny launcher, not a bundled Python: it finds `py -3` on this
machine and runs `main.py` with `pythonw.exe`. Rebuild it with
`py -3 tools/build_launcher.py`; set `JARVIS_PYTHON` to a full `python.exe`
path to force a specific interpreter.

Not stored in git: the Piper voice and other models (`models/`, downloaded by
`tools/setup_voice.py`), logs and caches (`logs/`), generated files (`output/`),
`__pycache__/` and `.env`. They are ignored by `.gitignore` and created on
first run.

On launch Jarvis greets you out loud ("Good morning, sir. All systems are
online…") and shows the capsule top-centre.

### Run Jarvis automatically at login (auto-start)
A shortcut named **`Jarvis.lnk`** is already in your Startup folder
(`Win+R` → `shell:startup`) and points to `D:\Projects\Jarvis\Jarvis.exe`.
Windows launches it whenever you sign in, so Jarvis is already waiting behind
`Ctrl+Alt+J`.

- **Test it now without rebooting:** run `shell:startup` and double-click
  `Jarvis.lnk` (or just double-click `Jarvis.exe`).
- **Turn it off:** Task Manager (`Ctrl+Shift+Esc`) → **Startup apps** → disable
  **Jarvis**, or delete `Jarvis.lnk` from `shell:startup`.
- **Startup folder vs. boot:** this starts at Windows sign-in, not before login
  (you want the desktop, audio and capsule ready). Only one copy runs at a time.
- `start_jarvis.vbs` is kept as a fallback for anyone who prefers a script
  shortcut; it now launches `Jarvis.exe` too.

### Optional: a local language model
Without any LLM, Jarvis still works: built-in skills run, and unknown tasks
become researched "knowledge drafts". With an LLM it also writes free-form
questions/plans, synthesizes new runnable skills (`kind: learned`) and can
draft custom Blender scripts.

- **Transformers backend (default):** `py -3 -m pip install torch transformers`,
  then set `model.model_id` in `config.yaml` (default `Qwen/Qwen2.5-0.5B-Instruct`,
  cached under `models/hf/`). Runs fully offline after the first download.
- **Any local OpenAI-style server** (LM Studio, llama.cpp server, vLLM, Ollama):
  set `llm.backend: openai_compatible`, `llm.base_url`, `llm.model`.
- **Voice wake word:** `openwakeword` is included in `requirements.txt`; run
  `py -3 tools/setup_wake.py` once to download the "Hey Jarvis" ONNX model
  (~6 MB). No PyAudio needed — audio is captured with `sounddevice`.

## Talking to Jarvis

- **`Ctrl+Alt+J`** (configurable: `ui.hotkey`) — opens a dark text box just
  below the capsule from anywhere in Windows. Type and press Enter; Esc cancels.
- **Right-click the capsule** → *Type a command…* / Reset position / Hide text / Quit.
- **Wake word** — say **"Hey Jarvis"** (needs the wake-word model and a cached
  STT model). Jarvis switches to *Listening…*: speak your request within 5 s;
  press `Ctrl+Alt+J` to type instead.
- **Terminal** — if Jarvis was launched from a console, just type commands there.
- **Drag** the capsule to move it (position is remembered and kept on-screen).

### What happens after you make a request
1. **Small talk** (greetings, thanks, "what can you do?") is answered directly.
2. **Payments / banking / cards / checkout** are refused immediately — always.
3. **2–5 cross-questions** appear as pop-ups under the capsule. Answer each in
   your own words; type `assume it yourself` (or "you decide") to let Jarvis
   choose the rest; type `cancel` (or `stop`) at any point to abort. Answers can
   be in English, Hindi or Hinglish.
4. **Unknown skill?** Jarvis asks *"Allow internet for this task?"*. If you say
   yes it searches the web, reads the best pages, and saves what it learned in
   `skills/<slug>/`:
   - with an LLM → a runnable **learned skill** (`steps.py`, AST-validated);
   - without → a **knowledge draft** (`NOTES.md` + summary) that Jarvis reads
     back to you.
   If you say no, nothing touches the network.
5. **Plan preview** — Jarvis shows a numbered plan and asks for confirmation:
   `yes` / `no` / `edit` (type the change you want). Destructive plans
   (delete, uninstall, format, overwrite…) additionally require typing
   `I confirm`.
6. **Execution** — the skill runs in an isolated subprocess with a timeout;
   progress streams into the capsule; the result is spoken in the JARVIS voice
   and logged to `logs/task_log.jsonl`.
7. **Failure** — for a learned skill, Jarvis offers to research the error
   online and update its notes.

### Safety
- Internet is **off by default**; every task that needs it asks first.
- Payment / banking pages and card details are hard-blocked at every stage.
- Destructive actions need the extra `I confirm` step.
- Internet consent is never reused silently for another task.

## Built-in skills
| Skill | What it does |
|-------|--------------|
| `blender_model` | "design a 3D model of a pencil" → writes/uses a bpy recipe, runs Blender headlessly, saves `.blend` + preview PNG (needs Blender installed; templates for pencil, mug, table, chair, dice; LLM for anything else) |
| `open_app` | Launch apps from Start Menu / PATH / App Paths (never URLs) |
| `organize_folder` | Sort a folder into Images/Documents/… with an undo log, never overwrites |
| `system_info` | OS, CPU, RAM, disks, GPU, battery + Jarvis voice/LLM/skills status |
| `web_research` | Search + read pages and summarise with sources (asks internet permission) |

Learned skills live next to the built-in ones in `skills/` and can be edited
by hand (`skill.yaml`, `steps.py`, `NOTES.md`).

## Overlay & UI
- Golden holographic JARVIS sphere in an acrylic capsule, per-pixel alpha,
  60 fps spring animations; states: idle, listening, thinking, speaking,
  awaiting answer, working.
- `ui: position`, `top_margin`, `fps`, `scale`, `hotkey` are configurable in
  `config.yaml`.
- Dev previews: `py -3 tools/preview_ui.py` (state PNGs) and
  `py -3 tools/showcase_ui.py` (live screenshots of each state).

## Tests & demos
- `py -3 tools/demo_flow.py` — scripted end-to-end walkthrough of every
  conversation path (Blender dry-run, payment block, `assume it yourself`,
  cancel, mock-LLM self-learning + running the learned skill).
- `py -3 tools/demo_flow.py --live-web` — also exercises real web research and
  the real no-LLM knowledge-draft flow (needs internet).
- `py -3 tools/setup_voice.py --check` / `--play` — voice status / demo line.
- `py -3 tools/setup_stt.py --check` / `--selftest` — STT status / self-test.
- `py -3 tools/setup_wake.py --check` — wake-word model status.

## Project layout
```
main.py                     thin entry point (config + JarvisAgent.start())
Jarvis.exe                  double-click launcher (built by tools/build_launcher.py)
launcher/JarvisLauncher.cs  small C# launcher source (no console, logs to logs/jarvis_console.log)
assets/jarvis.ico           launcher icon (rendered from ui/orb_renderer.py)
core/agent.py               conversation state machine (questions → learn → plan → confirm → execute)
core/persona.py             JARVIS voice phrases (English / Hindi / Hinglish)
core/task_planner.py        2–5 cross-questions + draft plan
core/permission_gate.py     payment block, destructive detection, confirm words
core/skills.py              skill loading, matching, saving, sandboxed subprocess runner
core/web_learner.py         web research (ddgs, cache) + self-learning (learned skills / knowledge drafts)
core/tts.py                 Piper JARVIS voice (Windows SAPI fallback), real loudness envelope
core/stt.py                 faster-whisper + sounddevice microphone listening
core/brain.py               optional local LLM (transformers or openai_compatible)
core/wake_word.py           openWakeWord "Hey Jarvis" listener (sounddevice + ONNX)
core/memory.py              JSONL task log
core/util.py                language detection, speech cleanup, JSON extraction
ui/                         holo_window.py (Win32 layered window), orb_renderer.py (Pillow), pill_overlay.py (controller), text_input.py (type box)
skills/                     built-in + learned skills (see skills/README.md)
tools/                      setup_voice.py, setup_stt.py, setup_wake.py, build_launcher.py, demo_flow.py, preview_ui.py, showcase_ui.py
models/                     piper voice (models/piper/), optional HF LLM cache (models/hf/)
logs/                       task_log.jsonl, skills/<run>/ logs, web_cache/, voice/
config.yaml                 all settings
```

## Troubleshooting
- **No voice?** `py -3 tools/setup_voice.py --play`. Without Piper, Jarvis
  falls back to Windows SAPI; without either it shows text only.
- **Jarvis.exe shows "already running" or exits at startup?** Only one Jarvis
  instance can run at a time — quit the existing capsule (right-click → Quit
  Jarvis) first. Startup errors are written to `logs\jarvis_console.log`.
- **Wake word doesn't work?** Say **"Hey Jarvis"** (the openWakeWord model is
  trained for that phrase), wait for the capsule to show *Listening…*, then
  speak within 5 seconds. Check `logs\jarvis_console.log` for
  `[WakeWord] openWakeWord ready` and `[WakeWord] Listening for wake words`.
  If it says `Model files missing`, run `py -3 tools/setup_wake.py`; if it says
  `Dependencies missing`, run `py -3 -m pip install -r requirements.txt`.
  `Ctrl+Alt+J` / right-click always work as a fallback.
- **Blender model fails?** Blender isn't installed or not at the configured
  path (`skills.blender.executable`). `skills.blender.dry_run: true` writes the
  script without launching Blender.
- **Web learning finds nothing?** Check your connection; try
  `learning.search_backend: wikipedia` in `config.yaml`. Results are cached in
  `logs/web_cache/` (search 24 h, pages 7 days).

Full spec: `jarvis_project.md`
