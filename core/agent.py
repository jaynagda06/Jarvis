"""
core/agent.py — JarvisAgent: the conversation state machine.

For every task, in order:
  1. Listen for a request (wake word + STT, Ctrl+Alt+J hotkey, right-click
     "Type a command…", the text box under the capsule, or console input).
  2. Small-talk (greetings / thanks / help) is answered directly.
  3. Payment / banking / card requests are refused immediately (hard block).
  4. Match an installed skill. 2–5 cross-questions are ALWAYS asked before
     any work; Jarvis never assumes unless the user says "assume it yourself".
  5. No skill? Ask "Allow internet for this task?" → research the web →
     learn a new skill (runnable "learned" skill with an LLM, otherwise a
     "knowledge" draft with researched notes). Needs the internet? Ask first.
  6. Draft a plan, show it, and wait for confirmation ("yes" / "no" / "edit";
     destructive plans additionally require typing "I confirm").
  7. Run the skill in an isolated subprocess, streaming progress to the pill.
  8. Speak the result in the JARVIS voice (English / Hindi / Hinglish) and
     log the task locally.

All blocking conversation work happens on one worker thread; UI callbacks
just push events into `inbox` (a thread-safe queue).
"""

from __future__ import annotations

import queue
import re
import sys
import threading
import time
from typing import Any, Optional

from core.brain import JarvisBrain
from core.memory import TaskMemory
from core.persona import greeting as persona_greeting
from core.persona import localize, phrase
from core.permission_gate import PermissionGate
from core.skills import Skill, SkillLibrary, SkillResult, slugify
from core.stt import make_stt
from core.task_planner import TaskPlanner
from core.tts import JarvisVoice
from core.util import clean_for_speech, detect_language, sanitize_for_speech, shorten
from core.wake_word import WakeWordListener
from core.web_learner import LearnResult, SkillLearner, WebResearcher

# ---------------------------------------------------------------------------
# Small exceptions used to unwind the conversation flow
# ---------------------------------------------------------------------------
class _Shutdown(Exception):
    pass


class _Cancelled(Exception):
    pass


_CANCEL_RE = re.compile(
    r"^(cancel|stop|abort|never\s?mind|nevermind|forget it|drop it|chhod do|chhodo|ruko|rehne do|nahi chahiye|band karo|bas)\b",
    re.I,
)
_SELF_DECIDE_RE = re.compile(
    r"\b(assume( it)?( yourself)?|you decide|you choose|you call it|your call|up to you|whatever you think|"
    r"your choice|use your (own )?judge?ment|aap decide karo|tum decide karo|aap tay karo|jo sahi lage|jo theek lage|"
    r"tumhari marzi|aapki marzi|jo aap chaho|jo tum chaho|jaisa aap kaho|jaisa tum kaho)\b",
    re.I,
)
_YES_RE = re.compile(
    r"^(ji\s+nahi|ji\s+nahin|ji\s+na|n|no|nope|nah|na|nahi|nahin|naa|not now|cancel|stop|abort|don'?t|do not|"
    r"mat karo|mat|ruko|rehne do|chhodo|never\s?mind|negative)\b",
    re.I,
)
_YES_RE_OK = re.compile(
    r"^(y|ye|yes|yep|yeah|yup|ya|sure|ok|okay|okey|proceed|go ahead|go for it|go|do it|please do|confirm|i confirm|"
    r"haan|han|ha|haanji|hanji|ji|ji haan|ji haan|bilkul|theek hai|thik hai|chalo|chal|karo|kro|zaroor)\b",
    re.I,
)


class JarvisAgent:
    def __init__(
        self,
        config: dict,
        ui=None,
        voice=None,
        brain=None,
        stt=None,
        wake_listener: Any = "auto",
        start_console: Optional[bool] = None,
    ):
        self.config = config or {}
        self._log_lock = threading.Lock()
        self._running = False
        self._shutdown_done = False
        self._active_skill_name = ""
        self._conversation = 0
        self.busy = False          # True while an interaction is being handled (handy for tests)

        acfg = self.config.get("agent", {}) or {}
        self.acfg = acfg
        self.greet_on_start = bool(acfg.get("greet_on_start", True))
        self.always_cross_question = bool(acfg.get("always_cross_question", True))
        self.language_pref = str(acfg.get("language", "auto") or "auto").lower()
        self.console_enabled = bool(acfg.get("console_input", True)) if start_console is None else bool(start_console)
        self.skill_timeout = float(acfg.get("skill_timeout_s", 600) or 600)
        self.context_overrides: dict = {}      # tests can force {"dry_run": True}

        # ---- core components ------------------------------------------
        self.memory = TaskMemory(self.config)
        self.permission_gate = PermissionGate(self.config)
        self.brain = brain if brain is not None else JarvisBrain(self.config)
        self.planner = TaskPlanner(self.config, self.permission_gate, self.memory, brain=self.brain)
        self.skills = SkillLibrary(self.config)
        self.voice = voice if voice is not None else JarvisVoice(self.config, on_log=self._log)
        self.stt = stt if stt is not None else make_stt(self.config, on_log=self._log)
        self.learner = SkillLearner(self.config, self.skills, brain=self.brain, researcher=None, on_log=self._log)

        if ui is None:
            from ui.pill_overlay import PillOverlay
            ui = PillOverlay(self.config, on_state_change=self._on_ui_state_change)
        self.ui = ui
        self._wire_ui()

        if wake_listener == "auto":
            self.wake_listener = WakeWordListener(self.config, on_wake_word=self._on_wake_word)
        else:
            self.wake_listener = wake_listener

        self.inbox: "queue.Queue[tuple]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._console_thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------
    # Logging helpers
    # ------------------------------------------------------------------
    def _log(self, msg: str) -> None:
        try:
            with self._log_lock:
                print(msg, flush=True)
        except Exception:
            pass

    def _wire_ui(self) -> None:
        try:
            self.ui.on_text_input = lambda text: self.inbox.put(("text", text))
        except Exception:
            pass
        try:
            self.ui.on_activate = lambda: self.inbox.put(("activate", None))
        except Exception:
            pass
        try:
            self.ui.on_input_cancel = lambda: self.inbox.put(("input_cancel", None))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # External event entry points (thread-safe)
    # ------------------------------------------------------------------
    def _on_ui_state_change(self, new_state: str) -> None:
        self._log(f"[UI] State -> {new_state}")

    def _on_wake_word(self, keyword: str) -> None:
        self._log(f"[Wake] Detected: {keyword}")
        self.inbox.put(("wake", keyword))

    def submit_text(self, text: str) -> None:
        """Programmatic/console input: queue a typed command or answer."""
        self.inbox.put(("text", str(text)))

    def activate(self) -> None:
        """Same as pressing Ctrl+Alt+J: open the input box."""
        self.inbox.put(("activate", None))

    def request_shutdown(self) -> None:
        self._running = False
        self.inbox.put(("shutdown", None))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Show the capsule, start background threads, block on the UI loop."""
        if self._running:
            return
        self._running = True
        self._log("[Jarvis] Starting offline agent...")
        self._log(f"[Jarvis] Voice: {getattr(self.voice, 'describe', lambda: 'n/a')()}  |  STT: {self.stt.status() if hasattr(self.stt, 'status') else 'n/a'}")
        self._log(f"[Jarvis] LLM: {self.brain.backend} ({'available' if getattr(self.brain, 'available', False) else 'not installed — heuristic mode'})  |  Skills: {', '.join(s.name for s in self.skills.list_skills())}")
        self.ui.show()
        self._worker = threading.Thread(target=self._worker_main, name="jarvis-worker", daemon=True)
        self._worker.start()
        self._start_console()
        if self.wake_listener is not None:
            try:
                self.wake_listener.start()
            except Exception as exc:
                self._log(f"[Wake] listener start failed: {exc}")
        try:
            self.ui.root.mainloop()
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def _start_console(self) -> None:
        if not self.console_enabled:
            return
        try:
            if sys.stdin is None or sys.stdin.closed:
                return
        except Exception:
            return

        def loop() -> None:
            try:
                while self._running:
                    line = sys.stdin.readline()
                    if line == "":
                        break
                    t = line.strip()
                    if not t:
                        continue
                    if t.lower() in ("exit", "quit", "/quit", "/exit"):
                        self.request_shutdown()
                        break
                    # echo so a terminal user sees their line even while the pill is up
                    self.inbox.put(("text", t))
            except Exception:
                pass

        self._console_thread = threading.Thread(target=loop, name="jarvis-console", daemon=True)
        self._console_thread.start()

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._running = False
        self._log("[Jarvis] Shutting down...")
        try:
            self.inbox.put(("shutdown", None))
        except Exception:
            pass
        try:
            if self.wake_listener is not None:
                self.wake_listener.stop()
        except Exception:
            pass
        try:
            if hasattr(self.voice, "stop"):
                self.voice.stop()
        except Exception:
            pass
        try:
            self.ui.destroy()
        except Exception:
            pass
        try:
            if self._worker is not None and self._worker.is_alive() and self._worker is not threading.current_thread():
                self._worker.join(timeout=2.5)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------
    def _worker_main(self) -> None:
        try:
            if self.greet_on_start:
                self._say(persona_greeting(self._default_lang()), lang="en")
            while self._running:
                try:
                    ev = self.inbox.get(timeout=0.25)
                except queue.Empty:
                    continue
                kind = ev[0]
                payload = ev[1] if len(ev) > 1 else None
                if kind == "shutdown":
                    break
                if kind == "text":
                    self.busy = True
                    try:
                        self._handle_new_request(text=str(payload), woke=False)
                    except _Shutdown:
                        break
                    except _Cancelled:
                        self._say(phrase("cancelled", self._default_lang()), lang=self._default_lang())
                    except Exception as exc:  # noqa: BLE001
                        self._log(f"[Agent] Error handling request: {type(exc).__name__}: {exc}")
                        import traceback
                        traceback.print_exc()
                        try:
                            self._say(phrase("failed", "en") + " " + str(exc), lang="en")
                        except Exception:
                            pass
                    finally:
                        self.busy = False
                elif kind in ("activate", "wake"):
                    self.busy = True
                    try:
                        self._handle_new_request(text=None, woke=(kind == "wake"))
                    except _Shutdown:
                        break
                    except _Cancelled:
                        self._say(phrase("cancelled", self._default_lang()), lang=self._default_lang())
                    except Exception as exc:  # noqa: BLE001
                        self._log(f"[Agent] Error starting interaction: {type(exc).__name__}: {exc}")
                    finally:
                        self.busy = False
                # "input_cancel" with no pending prompt is ignored
        except _Shutdown:
            pass
        except Exception as exc:  # noqa: BLE001
            self._log(f"[Agent] Fatal worker error: {exc}")
            import traceback
            traceback.print_exc()
        finally:
            self._running = False
            try:
                self.ui.destroy()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Prompting the user
    # ------------------------------------------------------------------
    def _default_lang(self) -> str:
        return self.language_pref if self.language_pref in ("en", "hi", "hinglish") else "en"

    def _language_for(self, text: str) -> str:
        if self.language_pref in ("en", "hi", "hinglish"):
            return self.language_pref
        return detect_language(text)

    def _show_prompt(self, prompt: str, placeholder: str = "", subtext: str = "", shown_text: Optional[str] = None,
                     state: str = "awaiting_answer") -> None:
        self.ui.close_input()
        self.ui.set_state(state)
        self.ui.set_text(shown_text if shown_text is not None else prompt, subtext or "")
        self.ui.ask_input(prompt, placeholder)

    def _get_text(self, prompt: str, placeholder: str = "", subtext: str = "", shown_text: Optional[str] = None,
                  state: str = "awaiting_answer", cancel_on_escape: bool = False) -> str:
        """Wait for typed text. Re-opens the text box on hotkey/right-click.

        Esc hides the box while keeping an in-task question pending; for the
        top-level command prompt (cancel_on_escape=True) Esc cancels back to idle.
        """
        self._show_prompt(prompt, placeholder, subtext, shown_text, state)
        while self._running:
            try:
                ev = self.inbox.get(timeout=0.25)
            except queue.Empty:
                continue
            kind = ev[0]
            payload = ev[1] if len(ev) > 1 else None
            if kind == "shutdown":
                raise _Shutdown()
            if kind == "text":
                self.ui.close_input()
                return str(payload if payload is not None else "")
            if kind in ("activate", "wake"):
                # (re)open the text box for the pending prompt
                self.ui.set_state(state)
                self.ui.set_text(shown_text if shown_text is not None else prompt, subtext or "")
                self.ui.ask_input(prompt, placeholder)
            elif kind == "input_cancel":
                if cancel_on_escape:
                    self.ui.close_input()
                    self.ui.set_state("idle")
                    self.ui.set_text("", phrase("idle_hint", self._default_lang()))
                    return ""
                hint = (subtext + "  ·  " if subtext else "") + "Press Ctrl+Alt+J to type your answer"
                self.ui.set_text(shown_text if shown_text is not None else prompt, hint[:120])
                self.ui.set_state(state)
        raise _Shutdown()

    @staticmethod
    def _clean_answer(text: str) -> str:
        t = " ".join(str(text or "").split()).strip()
        return t.strip('"').strip()

    @staticmethod
    def _parse_yes_no(text: str) -> Optional[bool]:
        t = re.sub(r"[.!?,;:]+$", "", str(text or "").strip().lower()).strip()
        if not t:
            return None
        if _YES_RE.match(t):
            return False
        if _YES_RE_OK.match(t):
            return True
        # a sentence that clearly starts with yes/no
        first = t.split()[0] if t.split() else ""
        if first in ("yes", "yeah", "yep", "sure", "haan", "han", "haanji", "bilkul", "ok", "okay"):
            return True
        if first in ("no", "nope", "nahi", "nahin", "na", "cancel", "stop"):
            return False
        return None

    @staticmethod
    def _means_self_decide(text: str) -> bool:
        return bool(_SELF_DECIDE_RE.search(str(text or "")))

    def _ask_yes_no(self, prompt: str, lang: str, placeholder: str = "yes / no") -> bool:
        while True:
            raw = self._get_text(prompt=prompt, placeholder=placeholder, subtext=placeholder, shown_text=prompt)
            ans = self._clean_answer(raw)
            if _CANCEL_RE.match(ans):
                raise _Cancelled()
            yn = self._parse_yes_no(ans)
            if yn is None:
                self._say(phrase("confirm_yes_short", lang), lang=lang, state_after="awaiting_answer")
                continue
            return yn

    # ------------------------------------------------------------------
    # Speaking
    # ------------------------------------------------------------------
    def _pill_text(self, spoken: str, limit: int = 380) -> str:
        t = clean_for_speech(spoken)
        if len(t) <= limit:
            return t
        cut = t[:limit]
        idx = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        if idx > limit * 0.5:
            return cut[: idx + 1].strip()
        return cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"

    def _say(self, text: str, lang: str = "en", state_after: str = "idle", pill_text: Optional[str] = None,
             subtext: str = "") -> None:
        spoken = sanitize_for_speech(text)
        shown = pill_text if pill_text is not None else self._pill_text(spoken)
        if state_after == "idle" and not subtext:
            subtext = phrase("idle_hint", lang)
        self.ui.set_state("speaking")
        self.ui.set_text(shown, subtext)
        played = False
        if self.voice is not None and getattr(self.voice, "available", False):
            try:
                played = bool(self.voice.speak(
                    spoken,
                    on_amplitude=lambda level: self.ui.set_amplitude(level),
                    blocking=True,
                ))
            except Exception as exc:  # noqa: BLE001
                self._log(f"[Voice] speak error: {exc}")
        if not played:
            time.sleep(0.03)
        try:
            self.ui.set_amplitude(0.0)
        except Exception:
            pass
        self.ui.set_state(state_after)

    def _on_progress(self, msg: str) -> None:
        """Called from inside SkillLibrary.run while a skill streams progress."""
        msg = str(msg or "").strip()
        if not msg:
            return
        try:
            self.ui.set_state("thinking")
            self.ui.set_text(msg, f"Running {self._active_skill_name}..." if self._active_skill_name else "Working...")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Main conversation flow
    # ------------------------------------------------------------------
    @staticmethod
    def _strip_wake(text: str) -> str:
        t = " ".join(str(text or "").split()).strip()
        t = re.sub(r"(?i)^(ok(ay)?\s+|hey\s+|hello\s+)?jarvis[\s,:\-]+", "", t).strip()
        return t

    def _smalltalk(self, request: str, lang: str) -> Optional[str]:
        low = request.lower().strip(" ?!.")
        if re.match(r"^(hi|hello|hey|hey there|namaste|namaskar|salaam|good (morning|afternoon|evening)|jarvis)\b", low):
            return persona_greeting(lang)
        if re.match(r"^(thanks|thank you|thankyou|thx|ty|shukriya|dhanyavaad|dhanyavad)\b", low):
            return phrase("thanks", lang)
        if re.match(r"^(bye|bye bye|goodbye|good night|see you|see ya|alvida|chalo bye)\b", low):
            return phrase("goodbye", lang)
        if re.match(r"^(who are you|what is your name|what's your name|introduce yourself|tum kaun ho|aap kaun ho|tumhara naam)\b", low):
            return (
                "I am Jarvis, your private AI butler, running locally on this PC. I ask a few clarifying questions before every task, "
                "learn new skills from the web when you allow it, and I never touch payments or banking."
            )
        if re.match(r"^(how are you|how's it going|kaise ho|kaisi ho|kya haal)\b", low):
            return "Absolutely spiffing, sir — all systems nominal. How may I be of service?"
        if re.match(r"^(what can you do|what do you do|help|capabilities|features|commands|kya kar sakte ho|madad)\b", low):
            skills = self.skills.list_skills()
            runnable = [s for s in skills if s.runnable]
            drafts = [s for s in skills if not s.runnable]
            names = ", ".join(s.name for s in runnable) or "none yet"
            msg = (
                "At your service, sir. I can help with: " + names + ". "
                "For anything I don't know yet, I ask your permission, research it online and save a new skill. "
                "I always ask a few clarifying questions first and wait for your confirmation before acting. "
                "Press Ctrl+Alt+J (or right-click the capsule) to type a command; I speak English, Hindi and Hinglish."
            )
            if drafts:
                msg += f" I also keep {len(drafts)} knowledge draft(s) I've researched."
            return msg
        return None

    def _handle_new_request(self, text: Optional[str] = None, woke: bool = False) -> None:
        self._conversation += 1
        lang = self._default_lang()

        # 1) Obtain the request ------------------------------------------------
        if text is None:
            if woke:
                transcript = ""
                if self.stt is not None and getattr(self.stt, "available", False):
                    self.ui.set_state("listening")
                    self.ui.set_text("Listening...", "Speak now, or press Ctrl+Alt+J to type")
                    try:
                        transcript = self.stt.listen() or ""
                    except Exception as exc:  # noqa: BLE001
                        self._log(f"[STT] listen error: {exc}")
                        transcript = ""
                if transcript:
                    self._log(f"[STT] Heard: {transcript}")
                    text = transcript
                else:
                    text = self._get_text(
                        prompt=phrase("ask_command", self._default_lang()),
                        placeholder="Type a command…  (Enter to send, Esc to cancel)",
                        subtext=phrase("idle_hint", self._default_lang()),
                        cancel_on_escape=True,
                    )
            else:
                text = self._get_text(
                    prompt=phrase("ask_command", self._default_lang()),
                    placeholder="Type a command…  (Enter to send, Esc to cancel)",
                    subtext=phrase("idle_hint", self._default_lang()),
                    cancel_on_escape=True,
                )

        request = self._strip_wake(text)
        if not request:
            self.ui.set_state("idle")
            return
        lang = self._language_for(request)
        self._log(f"[Agent] Request ({lang}): {request}")

        # 2) Small talk (not a task) -------------------------------------------
        small = self._smalltalk(request, lang)
        if small is not None:
            self._say(small, lang=lang)
            return

        # 3) Hard safety block: payments / banking ------------------------------
        verdict = self.permission_gate.evaluate(request)
        if not verdict.allowed:
            self._log(f"[Agent] BLOCKED: {', '.join(verdict.reasons)}")
            self._say(phrase("payment_blocked", lang), lang=lang)
            self.memory.log({"kind": "task", "request": request, "outcome": "blocked_payment", "reasons": verdict.reasons})
            return

        # 4) Match a skill ---------------------------------------------------------
        self.skills.reload()
        skill: Optional[Skill] = self.skills.find(request)
        self._log(f"[Agent] Matched skill: {skill.slug if skill else 'none'}")

        # 5) Cross-questions — ALWAYS, before any work starts ------------------------
        self.ui.set_state("thinking")
        self.ui.set_text(phrase("planning_questions", lang), "Preparing clarifying questions...")
        questions = self.planner.generate_clarifying_questions(request, skill=skill, language=lang) if self.always_cross_question else []
        answers: dict = {}
        answer_list: list[str] = []
        self_decision = False
        try:
            for i, q in enumerate(questions):
                if self_decision:
                    break
                ans = ""
                attempts = 0
                while attempts < 2:
                    attempts += 1
                    raw = self._get_text(
                        prompt=q,
                        placeholder="Type your answer…  (or 'you decide' to let me choose)",
                        subtext=phrase("question_counter", lang, i=i + 1, n=len(questions)),
                        shown_text=q,
                    )
                    ans = self._clean_answer(raw)
                    if ans:
                        break
                    # empty answer → nudge once instead of assuming
                    self._say(phrase("empty_answer", lang), lang=lang, state_after="awaiting_answer")
                if not ans:
                    answers[q] = "(no preference — use your judgement)"
                    continue
                if _CANCEL_RE.match(ans):
                    raise _Cancelled()
                if self._means_self_decide(ans):
                    self_decision = True
                    answers[q] = "Use your own judgement (user said: assume it yourself)"
                    self._say(phrase("self_decide_ok", lang), lang=lang, state_after="awaiting_answer")
                    continue
                answers[q] = ans
                answer_list.append(ans)
            answers["raw"] = "\n".join(answer_list)
        except _Cancelled:
            self._say(phrase("cancelled", lang), lang=lang)
            self.memory.log({"kind": "task", "request": request, "outcome": "cancelled", "stage": "questions"})
            return

        answers_text = request + "\n" + "\n".join(answer_list)
        internet_granted = False
        learning: Optional[LearnResult] = None
        learning_cfg = self.config.get("learning", {}) or {}

        # 6) Unknown skill → ask internet permission → self-learn ---------------------
        if skill is None:
            try:
                allow = self._ask_yes_no(phrase("checking_internet", lang), lang)
            except _Cancelled:
                self._say(phrase("cancelled", lang), lang=lang)
                return
            if not allow:
                self._say(phrase("internet_denied", lang), lang=lang)
                self.memory.log({"kind": "task", "request": request, "outcome": "needs_learning", "internet": False})
                return
            internet_granted = True
            learning = self._learn(request, answers_text, lang)
            if not learning.ok:
                err = localize(learning.error or "I couldn't learn this right now.", lang, self.brain)
                self._say(err, lang=lang)
                self.memory.log({"kind": "task", "request": request, "outcome": "learn_failed", "error": learning.error})
                return
            skill = learning.skill
            self._log(f"[Agent] Learned skill: {skill.slug} ({skill.kind})")
            if learning.kind == "learned":
                intro = localize(learning.message, lang, self.brain)
                self._say(intro, lang=lang)
            else:
                # Knowledge draft: share what was researched; nothing to execute yet
                msg = learning.message
                say_msg = localize(msg, lang, self.brain) if lang != "en" else msg
                self._say(say_msg, lang=lang)
                self.memory.log({"kind": "task", "request": request, "skill": skill.slug, "outcome": "knowledge", "message": shorten(msg, 240)})
                return

        # 7) Existing skill that needs the internet → ask permission -------------------
        if skill.requires_internet and not internet_granted:
            try:
                allow = self._ask_yes_no(phrase("internet_permission", lang), lang)
            except _Cancelled:
                self._say(phrase("cancelled", lang), lang=lang)
                return
            if not allow:
                self._say(phrase("internet_denied", lang), lang=lang)
                self.memory.log({"kind": "task", "request": request, "skill": skill.slug, "outcome": "internet_denied"})
                return
            internet_granted = True

        # Knowledge-only skill matched directly (draft saved earlier) -------------------
        if not skill.runnable:
            summary = SkillLearner._summarize_knowledge(skill.notes or "")
            msg = (f"I have a knowledge draft for this, '{skill.name}', saved in skills/{skill.slug}/NOTES.md — but no runnable steps yet. "
                   f"Here is the gist: {summary}")
            self._say(localize(msg, lang, self.brain) if lang != "en" else msg, lang=lang)
            self.memory.log({"kind": "task", "request": request, "skill": skill.slug, "outcome": "knowledge"})
            return

        # 8) Plan → confirm → execute ---------------------------------------------------
        combined = answers_text + "\n" + " ".join(skill.plan_steps or [])
        final_verdict = self.permission_gate.evaluate(combined, needs_internet=bool(skill.requires_internet and internet_granted))
        if not final_verdict.allowed:
            self._say(phrase("payment_blocked", lang), lang=lang)
            return
        destructive = bool(final_verdict.destructive or self.permission_gate.is_destructive(request))

        plan = self.planner.draft_plan(request, answers, skill=skill, language=lang, learning=learning)
        self._log("[Agent] Draft plan:\n" + plan)
        while True:
            self.ui.set_state("thinking")
            self.ui.set_text(phrase("thinking", lang), "Drafting the plan...")
            try:
                decision = self._ask_confirmation(plan, destructive, lang)
            except _Cancelled:
                self._say(phrase("cancelled", lang), lang=lang)
                self.memory.log({"kind": "task", "request": request, "skill": skill.slug, "outcome": "cancelled", "stage": "confirm"})
                return
            if decision == "edit":
                try:
                    change = self._get_text(
                        prompt=phrase("edit_plan", lang),
                        placeholder="What would you like to change?",
                        subtext="Type the change, or 'cancel' to stop",
                        shown_text=phrase("edit_plan", lang),
                    )
                except _Cancelled:
                    self._say(phrase("cancelled", lang), lang=lang)
                    return
                change = self._clean_answer(change)
                if _CANCEL_RE.match(change):
                    raise _Cancelled()
                if not change:
                    continue
                answer_list.append("Change requested: " + change)
                answers["_changes"] = list(answers.get("_changes") or []) + [change]
                answers["raw"] = "\n".join(answer_list)
                combined = request + "\n" + "\n".join(answer_list)
                fv2 = self.permission_gate.evaluate(combined)
                if not fv2.allowed:
                    self._say(phrase("payment_blocked", lang), lang=lang)
                    return
                plan = self.planner.draft_plan(request, answers, skill=skill, language=lang, learning=learning)
                self._log("[Agent] Revised plan:\n" + plan)
                continue
            if decision == "no":
                self._say(phrase("cancelled", lang), lang=lang)
                self.memory.log({"kind": "task", "request": request, "skill": skill.slug, "outcome": "cancelled", "stage": "confirm"})
                return
            break  # confirmed

        # 9) Execute ---------------------------------------------------------------------
        result = self._execute(skill, request, answers, lang, internet_granted)
        ok = result.ok
        message = result.message or (phrase("done", lang) if ok else phrase("failed", lang))
        self.memory.log({
            "kind": "task", "request": request, "answers": answers, "skill": skill.slug, "skill_kind": skill.kind,
            "outcome": "ok" if ok else "failed", "duration_s": round(result.duration, 2), "message": shorten(message, 300),
            "data": {k: v for k, v in (result.data or {}).items() if isinstance(v, (str, int, float, bool))},
            "internet": internet_granted,
        })

        if ok:
            say_msg = localize(message, lang, self.brain) if lang != "en" else message
            self._say(say_msg, lang=lang)
            return

        # 10) Failure handling -------------------------------------------------------------
        fail_line = localize(message, lang, self.brain) if lang != "en" else message
        self._say(fail_line, lang=lang)
        needs = result.data or {}
        if needs.get("needs_blender") or needs.get("needs_llm"):
            return
        if skill.kind == "learned" and bool(learning_cfg.get("enabled", True)):
            try:
                offer = self._ask_yes_no(phrase("learning_offer", lang), lang)
            except _Cancelled:
                return
            if not offer:
                return
            if not internet_granted:
                try:
                    allow = self._ask_yes_no(phrase("internet_permission", lang), lang)
                except _Cancelled:
                    return
                if not allow:
                    self._say(phrase("internet_denied", lang), lang=lang)
                    return
                internet_granted = True
            try:
                imp = self._improve(skill, request, message, answers_text, lang)
                if imp.ok:
                    note = localize(imp.message, lang, self.brain) if lang != "en" else imp.message
                    self._say(note, lang=lang)
            except Exception as exc:  # noqa: BLE001
                self._log(f"[Agent] improve failed: {exc}")

    # ------------------------------------------------------------------
    # Sub-flows
    # ------------------------------------------------------------------
    def _researcher(self, permitted: bool) -> WebResearcher:
        return WebResearcher(self.config, permitted=permitted, on_log=self._log)

    def _learn(self, request: str, answers_text: str, lang: str) -> LearnResult:
        self.ui.set_state("thinking")
        self.ui.set_text("Learning something new...", "Researching the web — internet permitted for this task")
        learner = SkillLearner(self.config, self.skills, brain=self.brain, researcher=self._researcher(True), on_log=self._log)

        def prog(msg: str) -> None:
            self._on_progress(msg)

        try:
            return learner.learn(request, answers_text, on_progress=prog)
        except Exception as exc:  # noqa: BLE001
            self._log(f"[Agent] learn error: {exc}")
            return LearnResult(False, "failed", error=f"Self-learning failed: {exc}")

    def _improve(self, skill: Skill, request: str, failure: str, answers_text: str, lang: str) -> LearnResult:
        self.ui.set_state("thinking")
        self.ui.set_text("Researching the error...", "Learning from what went wrong")
        learner = SkillLearner(self.config, self.skills, brain=self.brain, researcher=self._researcher(True), on_log=self._log)
        return learner.improve(skill, request, failure, answers_text, on_progress=self._on_progress)

    def _ask_confirmation(self, plan: str, destructive: bool, lang: str) -> str:
        prompt = phrase("confirm_prompt", lang)
        placeholder = phrase("confirm_placeholder", lang)
        if destructive:
            placeholder = phrase("destructive_warning", lang)[:80]
        while True:
            raw = self._get_text(
                prompt=prompt,
                placeholder=placeholder,
                subtext="yes / no  ·  or 'edit' to change the plan",
                shown_text=plan,
                state="awaiting_answer",
            )
            ans = self._clean_answer(raw)
            low = ans.lower()
            if not low:
                continue
            if re.match(r"^(edit|change|modify|update|badlo|badal|badlav)\b", low):
                return "edit"
            yn = self._parse_yes_no(low)
            if yn is None:
                self._say(phrase("confirm_yes_short", lang), lang=lang, state_after="awaiting_answer")
                continue
            if not yn:
                return "no"
            if destructive and not self.permission_gate.confirm_word_ok(low):
                self._say(phrase("destructive_warning", lang), lang=lang, state_after="awaiting_answer")
                prompt = phrase("destructive_warning", lang)
                placeholder = "I confirm"
                continue
            return "yes"

    def _execute(self, skill: Skill, request: str, answers: dict, lang: str, internet_granted: bool) -> SkillResult:
        self._active_skill_name = skill.name
        try:
            self.ui.set_state("thinking")
            self.ui.set_text(phrase("working", lang), f"Running {skill.name}...")
            ctx: dict = {"internet_permitted": bool(internet_granted), "language": lang}
            ctx.update(self.context_overrides or {})
            self._log(f"[Agent] Running skill '{skill.slug}' with context { {k: v for k, v in ctx.items() if k != 'output_dir'} }")
            result = self.skills.run(
                skill, request, answers=answers, context=ctx, timeout=self.skill_timeout, on_progress=self._on_progress,
            )
            self.skills.record_use(skill, result.ok, result.message)
            self._log(f"[Agent] Skill '{skill.slug}' finished ok={result.ok} in {result.duration:.2f}s: {shorten(result.message, 200)}")
            return result
        finally:
            self._active_skill_name = ""
