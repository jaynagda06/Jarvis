# Jarvis — Offline Personal AI Agent

## Vision
A fully offline, privacy-first personal AI agent ("Jarvis") that runs locally on Windows 11 with the wit and calm of Iron Man's J.A.R.V.I.S.
- No internet unless you explicitly allow it for a task.
- Always asks 2–5 clarifying cross-questions before any work; never assumes unless you tell it to.
- Teaches itself new skills from the web (with your permission) when it lacks one.
- Controls your machine only when you ask, and never touches payments or banking.
- Replies in a JARVIS-style British butler voice; understands English, Hindi and Hinglish.
- Holographic golden JARVIS capsule overlay showing idle / listening / thinking / speaking / awaiting-answer states.

## Stack (as built)
| Layer | Choice | Notes |
|-------|--------|-------|
| OS | Windows 11 | Win32 via ctypes, no Tkinter needed for the capsule |
| UI | Win32 per-pixel-alpha layered window + Pillow | Golden holographic sphere in an acrylic capsule, 60 fps spring animations, global hotkey + text-box popup (`ui/text_input.py`) |
| TTS | Piper ONNX (`piper-tts`) → Windows SAPI fallback | Community JARVIS voice `jgkawell/jarvis` "high" (MIT) in `models/piper/jarvis/`; Hindi voice slots configured; real loudness envelope drives the waveform |
| STT | faster-whisper (CTranslate2) + sounddevice | Offline multilingual Whisper (`small`, int8) cached by `tools/setup_stt.py`; optional, typed input always works |
| Wake word | openWakeWord ONNX + sounddevice | Say **"Hey Jarvis"** (`hey_jarvis_v0.1`, fetched by `tools/setup_wake.py`); no PyAudio needed. Without the package/model or cached STT model use `Ctrl+Alt+J` |
| Brain (LLM) | Pluggable `JarvisBrain`: Transformers (default) or OpenAI-compatible local server, or `none` | Optional. Without an LLM Jarvis runs in heuristic mode (skills, planner heuristics, knowledge drafts) |
| Web research / learning | `ddgs` meta-search + readable page extraction + on-disk cache | Only ever runs after explicit per-task internet consent; `logs/web_cache/` (search 24 h, pages 7 d) |
| Skills | Folder per skill: `skill.yaml` + `NOTES.md` + optional `steps.py` | Built-in: Blender 3D model, open app, organize folder, system info, web research. Learned skills are saved the same way |
| Safety | `core/permission_gate.py` | Payment/banking hard block, destructive-action detection (whole-word), extra `I confirm` step, internet consent per task |
| Storage | `D:\Projects\Jarvis` | Code, models, logs, skills |

## Project structure
```
D:\Projects\Jarvis\
├── jarvis_project.md        # This document
├── README.md                # Quick start + usage
├── config.yaml              # Agent, voice, STT, LLM, learning, skills, UI, safety
├── requirements.txt         # Dependencies (core + optional)
├── main.py                  # Thin entry point: load config → JarvisAgent.start()
├── start_jarvis.vbs         # Fallback launcher (starts Jarvis.exe)
├── Jarvis.exe               # Windowless double-click launcher (launcher/JarvisLauncher.cs)
├── core/
│   ├── agent.py             # Conversation state machine + worker thread
│   ├── persona.py           # JARVIS voice lines (en / hi / hinglish) + localize()
│   ├── task_planner.py      # 2–5 cross-questions + draft plan (LLM or heuristics)
│   ├── permission_gate.py   # Payment block, destructive flag, confirm words
│   ├── skills.py            # Skill library: load, match, save, run (subprocess), stats
│   ├── web_learner.py       # WebResearcher (search/fetch/cache) + SkillLearner (learn/improve) + AST validation
│   ├── brain.py             # Optional local LLM backends
│   ├── tts.py               # JarvisVoice: Piper / SAPI synthesis + playback + envelope
│   ├── stt.py               # JarvisSTT: mic recording with silence detection + transcription
│   ├── wake_word.py         # openWakeWord "Hey Jarvis" listener (sounddevice + ONNX)
│   ├── memory.py            # JSONL task log + recent queries
│   └── util.py              # Language detection, speech cleanup, JSON extraction
├── ui/
│   ├── holo_window.py       # Win32 layered window, menu, hotkeys (RegisterHotKey)
│   ├── orb_renderer.py      # Pillow renderer: sphere, glass capsule, text, waveform (palette here)
│   ├── pill_overlay.py      # Controller: springs, layout, states, popup/hotkey wiring
│   └── text_input.py        # Dark always-on-top text box (Enter submits, Esc cancels)
├── skills/
│   ├── _sdk.py              # Helper SDK for skill scripts
│   ├── README.md            # How to write / edit skills
│   ├── blender_model/       # 3D model in Blender (pencil, mug, table, chair, dice templates + LLM bpy)
│   ├── open_app/            # Launch apps (Start Menu, PATH, App Paths) — never URLs
│   ├── organize_folder/     # Sort files into categories with undo log
│   ├── system_info/         # OS / CPU / RAM / disks / GPU / battery / Jarvis status
│   └── web_research/        # Search + summarise with sources (needs internet consent)
├── tools/
│   ├── setup_voice.py       # Download JARVIS Piper voice + demo line
│   ├── setup_stt.py         # Download Whisper model + self-test
│   ├── setup_wake.py        # Download "Hey Jarvis" openWakeWord model (~6 MB)
│   ├── demo_flow.py         # Scripted end-to-end conversation tests
│   ├── preview_ui.py        # Render each UI state to PNG
│   └── showcase_ui.py       # Run the real overlay and screenshot each state
├── models/                  # piper voices (models/piper/), optional HF LLM cache (models/hf/)
├── logs/                    # task_log.jsonl, skills/, web_cache/, voice/, ui_preview/
└── output/                  # Blender scripts, .blend, renders, organized-folder undo logs
```

## Behavior contract
1. **Wake / input**: say **"Hey Jarvis"** (openWakeWord + sounddevice; needs the model from `tools/setup_wake.py` and cached STT) and speak within 5 s; or press `Ctrl+Alt+J` (configurable) to open the text box under the capsule (Enter sends, Esc cancels); right-click → *Type a command…*; console input works if launched from a terminal. After the greeting, the capsule stays on-screen top-center (its position is clamped to the display).
2. **Small talk** (greetings, thanks, help, identity) is answered directly in the JARVIS voice.
3. **Safety first**: payment / banking / card / checkout requests are refused immediately and logged.
4. **Clarification**: before any task Jarvis asks **2–5 cross-questions**. They come from the LLM when available, else the matched skill's `questions` or request-specific heuristics, topped up with generic ones. Typing `assume it yourself` / `you decide` lets Jarvis decide the remaining answers; `cancel`/`stop` aborts at any prompt; an empty answer is nudged once rather than assumed.
5. **Learning**: if no skill matches, Jarvis asks *"Allow internet for this task?"* (or *"…I can research it online and learn how to do it — Allow internet for this task?"*). If allowed: search → read top pages → save a **learned** runnable skill when a local LLM can write valid, AST-checked code, else a **knowledge draft** (`NOTES.md`) whose gist Jarvis reads aloud. If denied, it stops politely without touching the network.
6. **Plan**: a numbered draft plan is shown with a `Confirm? (yes / no)` prompt; the pill shows it, the text box accepts `yes` / `no` / `edit` (then describes the change; the plan is redrafted). Existing skills that need internet ask the internet question first.
7. **Destructive actions** (delete, uninstall, format, overwrite, …): besides the normal confirmation, Jarvis requires typing `I confirm`.
8. **Execute**: the skill's `steps.py` runs in a subprocess (isolated env, timeout), streaming progress to the capsule. Result is spoken in the JARVIS voice and written to `logs/task_log.jsonl`.
9. **Learn from failure**: for learned skills, an offer to research the error online (internet consent again) updates the skill's notes.
10. **Languages**: replies and phrases are localised for English, Hindi and Hinglish (canned persona lines cover all three; LLM-generated text follows the request language; without an LLM, dynamic skill text stays English).

## Conversation states in the capsule
| State | Visual | Meaning |
|-------|--------|---------|
| Idle | Compact glass capsule, softly glowing golden orb | Waiting for a command |
| Listening | Capsule expands, live waveform | Microphone active after wake word |
| Thinking | Rings and swirl accelerate ("PROCESSING") | Researching, planning, running a skill |
| Speaking | Orb pulses with the real voice waveform | TTS playing |
| Awaiting answer | Tall capsule grows to fit the text, blinking caret | A question / plan confirmation is waiting in the text box |

## Quick start
1. Install Python 3.10+ (built and verified on Python 3.14) on Windows 11.
2. `cd D:\Projects\Jarvis`
3. `py -3 -m pip install -r requirements.txt`
4. `py -3 tools/setup_voice.py` — downloads the JARVIS Piper voice (~109 MB) and synthesises a demo line into `logs/voice/`.
5. Optional: `py -3 tools/setup_stt.py` (offline speech-to-text), `py -3 tools/setup_wake.py` (wake-word model), `py -3 -m pip install torch transformers` (local LLM). `openwakeword` itself is in `requirements.txt`.
6. `py -3 main.py` — or double-click `Jarvis.exe` (or run `Jarvis.lnk` from `shell:startup`).
7. Talk to Jarvis: say **"Hey Jarvis"** and speak, or press `Ctrl+Alt+J` (or right-click the capsule) and type, e.g. `design a 3D model of a pencil`. Type your answers to the cross-questions, then `yes` to confirm.
8. Blender itself must be installed (blender.org) for the Blender skill to build/render models; otherwise set `skills.blender.dry_run: true` to only write the script, or let Jarvis explain what's missing.

## Running the tests
- `py -3 tools/demo_flow.py` — offline scenarios: Blender pencil dry-run, payment block, unknown task with internet denied, system info, mock-LLM self-learning + executing the learned skill, `assume it yourself`, cancel.
- `py -3 tools/demo_flow.py --live-web` — adds real web research and the real no-LLM knowledge-draft flow.
- `py -3 tools/setup_stt.py --selftest` — synthesises a line with the Jarvis voice and transcribes it to prove STT works.

## Auto-start on Windows boot
- `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Jarvis.lnk` points to `D:\Projects\Jarvis\Jarvis.exe`, so Jarvis starts (no console window) at Windows sign-in.
- `start_jarvis.vbs` is kept as a fallback launcher and now starts `Jarvis.exe` too.
- Remove `Jarvis.lnk` (or disable **Jarvis** in Task Manager → Startup apps) to turn auto-start off.

## Status of the phases
- Phase 1 (done): holographic golden capsule overlay, config, core skeleton.
- Phase 2 (done): Piper JARVIS TTS (SAPI fallback), faster-whisper STT, text input popup + global hotkey.
- Phase 3 (done): cross-questioning planner, permission gate, confirmation flow, JARVIS persona (en/hi/hinglish).
- Phase 4 (partial): built-in skills `open_app`, `organize_folder`, `system_info`, `web_research`, `blender_model`. Full Windows UI-Automation mouse/keyboard control (pywinauto) is not implemented yet.
- Phase 5 (done, redesigned): web self-learning — instead of "learn by watching", Jarvis researches unknown tasks online with permission, saves `learned` or `knowledge` skills, and improves notes after failures. `learn_by_watching` remains a config placeholder.
- Phase 6 (future): PixelPerch plugin integration.

## Known limitations
- No `torch`/`transformers` on the current machine → LLM features (LLM-written questions, runnable learned skills, custom bpy scripts) are exercised only with mocked LLMs; everything else works without an LLM.
- Blender is not installed on the current machine → the Blender skill is verified in dry-run (script generation, valid Python); real headless build/render needs Blender installed.
- Wake-word model is fetched into the `openwakeword` package directory (`models/wake_words/*.onnx` custom models also supported). If models are missing after a reinstall, run `py -3 tools/setup_wake.py`.
- Hindi TTS voice is configured but not downloaded (`models/piper/hi_IN-pratham-medium.onnx`); replies still appear in Hindi/Hinglish text.
