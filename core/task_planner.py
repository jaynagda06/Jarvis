"""
TaskPlanner — generates cross-questions and draft plans before any task runs.

Rules baked in here:
  * Every task gets 2–5 clarifying cross-questions before any work begins.
  * Jarvis never assumes missing details unless the user says "assume it
    yourself" (the agent handles that flag; the planner just asks).
  * Plans are drafts only: nothing executes until the user confirms.

When a local LLM is available it writes the questions/plan (in the user's
language); otherwise deterministic heuristics + the matched skill's own
`questions` and `plan_steps` (from skill.yaml) are used.
"""

from __future__ import annotations

import re
from typing import List, Optional

from core.util import detect_language, extract_json, shorten

_LANG_NAME = {"en": "English", "hi": "Hindi (Devanagari script)", "hinglish": "Hinglish (Hindi written in Roman/Latin script)"}

_GENERIC_QUESTIONS = [
    "Could you describe exactly what the finished result should look like, and what would count as a success for you?",
    "Are there any constraints I should respect — files, tools, time, or anything you'd like me to avoid?",
    "Do you have a preferred tool or method in mind, or would you like me to choose?",
    "Would you like me to save the result or notes so we can reuse it later?",
    "Is there anything specific about the output format you want — for example a file, a summary, or an on-screen result?",
]

_NO_PREF = "No particular preference — I trust your judgement."


class TaskPlanner:
    def __init__(self, config: dict, permission_gate, memory, brain=None):
        self.config = config or {}
        self.permission_gate = permission_gate
        self.memory = memory
        self.brain = brain
        acfg = self.config.get("agent", {}) or {}
        self.min_questions = int(acfg.get("min_questions", 2) or 2)
        self.max_questions = int(acfg.get("max_questions", 5) or 5)
        self.always_cross_question = bool(acfg.get("always_cross_question", True))

    # ------------------------------------------------------------------
    # Cross-questions
    # ------------------------------------------------------------------
    def _finalize(self, questions: List[str], prefix: List[str] | None = None) -> List[str]:
        out: List[str] = []
        seen: set[str] = set()
        for q in (prefix or []) + list(questions or []):
            s = " ".join(str(q or "").split()).strip()
            if not s:
                continue
            if len(s) > 180:
                s = shorten(s, 177)
            if len(s) < 8:
                continue
            key = s.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(s)
            if len(out) >= self.max_questions:
                break
        # Guarantee the minimum: fill with generic questions not already asked
        for g in _GENERIC_QUESTIONS:
            if len(out) >= self.min_questions:
                break
            if g.lower() not in seen:
                seen.add(g.lower())
                out.append(g)
        return out

    def _llm_questions(self, user_request: str, skill, language: str) -> List[str]:
        if self.brain is None or not getattr(self.brain, "available", False):
            return []
        lang = _LANG_NAME.get(language, "English")
        skill_note = ""
        if skill is not None:
            skill_note = f"The matched skill is '{skill.name}' ({skill.description}). Useful topics to clarify: {shorten('; '.join(skill.questions) or skill.description, 500)}"
        prompt = (
            f"User request: {user_request}\n{skill_note}\n"
            f"Write {self.min_questions + 1} to {self.max_questions} short, specific clarifying cross-questions for the user "
            f"before any work starts. They must be genuinely useful for THIS request (what/which/how/where/preferences), "
            f"not filler, each a single sentence, max 25 words, written in {lang}. "
            'Reply with JSON only: {"questions": ["...", "..."]}'
        )
        try:
            raw = self.brain.chat([{"role": "user", "content": prompt}], max_new_tokens=260, temperature=0.4)
        except Exception:
            return []
        data = extract_json(raw) if raw else None
        qs: list = []
        if isinstance(data, dict) and isinstance(data.get("questions"), list):
            qs = [str(x) for x in data["questions"] if str(x).strip()]
        elif isinstance(data, list):
            qs = [str(x) for x in data if str(x).strip()]
        # NOTE: no generic padding here — the caller needs to know whether the
        # LLM truly produced questions, otherwise heuristics/skills are skipped.
        out: List[str] = []
        seen: set[str] = set()
        for q in qs:
            s = " ".join(q.split()).strip()
            if len(s) < 8:
                continue
            if len(s) > 180:
                s = shorten(s, 177)
            if s.lower() in seen:
                continue
            seen.add(s.lower())
            out.append(s)
            if len(out) >= self.max_questions:
                break
        return out

    def generate_clarifying_questions(self, user_request: str, skill=None, language: Optional[str] = None) -> List[str]:
        """Return 2–5 cross-questions to ask before planning/executing."""
        language = language or detect_language(user_request)
        if not self.always_cross_question:
            return []
        req = " ".join(str(user_request or "").lower().split())

        # 1) LLM-written questions (most relevant, in the user's language)
        llm_q = self._llm_questions(user_request, skill, language)
        if len(llm_q) >= self.min_questions:
            return self._finalize(llm_q)[: self.max_questions]

        # 2) Skill-provided questions first (skill.yaml -> questions:)
        questions: List[str] = list(llm_q)
        if skill is not None:
            questions.extend(str(q) for q in (skill.questions or []))

        # 3) Keyword heuristics when there's no skill (or as a top-up)
        if skill is None:
            if any(w in req for w in ["folder", "file", "download", "desktop", "organize", "organise", "sort", "tidy"]):
                questions.extend([
                    "Which folder should I work in — Downloads, Desktop, or another path?",
                    "Should I sort by file type, date, size, or name?",
                    "Should I move the files into subfolders, or only show you a preview first?",
                ])
            elif any(w in req for w in ["open", "launch", "start app", "kholo", "run "]) and not any(w in req for w in ["3d", "blender", "model"]):
                questions.extend([
                    "Which application should I open, and is it a desktop program or a website?",
                    "Should I open a specific file or folder inside it, or just the app itself?",
                ])
            elif any(w in req for w in ["web", "search", "internet", "google", "online", "news", "latest", "who is", "what is", "capital"]):
                questions.extend([
                    "What exactly should I look up, and would a short summary or the full details with links suit you better?",
                    "Should I stick to official or well-known sources, and how recent does the information need to be?",
                ])
            elif any(w in req for w in ["delete", "remove", "uninstall", "format", "wipe", "clean"]):
                questions.extend([
                    "Which exact items should be removed, and should I back them up first?",
                    "How certain are you about this — I'll ask for an explicit confirmation before anything is deleted.",
                ])
            else:
                questions.extend([
                    "What exactly would you like as the end result, and how detailed should it be?",
                    "Do you have a preferred tool, format or style for this, or shall I choose the best approach?",
                ])

        # Add generic discovery questions to reach a comfortable count
        # (a skill's own questions are kept as-is when they already meet the minimum;
        #  the heuristic path pads up to 3).
        if skill is not None:
            target = max(self.min_questions, len(questions))
        else:
            target = max(self.min_questions, 3)
        for g in _GENERIC_QUESTIONS:
            if len(questions) >= target:
                break
            questions.append(g)
        return self._finalize(questions)[: self.max_questions]

    # ------------------------------------------------------------------
    # Draft plan
    # ------------------------------------------------------------------
    def _heuristic_steps(self, user_request: str, answers: dict, skill, learning) -> List[str]:
        steps: List[str] = []
        if learning is not None and getattr(learning, "kind", "") == "knowledge":
            steps = [
                "Share what I found and saved as a knowledge draft",
                "Keep the notes ready so we can turn them into automated steps later",
            ]
            return steps
        if skill is not None and skill.plan_steps:
            steps = list(skill.plan_steps)
            return steps
        req = str(user_request or "").lower()
        if any(w in req for w in ["folder", "file", "organize", "organise", "sort", "tidy"]):
            steps = ["List the files in the folder you chose", "Group them using the scheme you confirmed", "Move or process them without overwriting anything and report the result"]
        elif any(w in req for w in ["open", "launch", "kholo"]):
            steps = ["Launch the application you named", "Confirm the window opened"]
        elif any(w in req for w in ["search", "web", "internet", "online", "news"]):
            steps = ["Search the web for your question", "Read the most reliable matching sources", "Summarise the answer with source links"]
        else:
            steps = ["Clarify the exact outcome you want", "Carry out the task step by step", "Report the result and save anything worth keeping"]
        return steps

    def _llm_plan(self, user_request: str, answers: dict, skill, language: str) -> List[str]:
        if self.brain is None or not getattr(self.brain, "available", False):
            return []
        lang = _LANG_NAME.get(language, "English")
        ans_lines = "\n".join(f"- Q: {k}\n  A: {v}" for k, v in (answers or {}).items() if k != "raw")
        skill_note = f"Matched skill: {skill.name} — {skill.description}. Steps it provides: {shorten('; '.join(skill.plan_steps), 500)}" if skill is not None else "No existing skill matched; Jarvis will handle it generically."
        prompt = (
            f"User request: {user_request}\n{skill_note}\nClarifying answers:\n{ans_lines}\n\n"
            f"Draft a concise numbered plan (3 to 6 steps) to accomplish this request, in {lang}, plain text, one short step per line, "
            "no heading, no confirmation line. Do not perform the task."
        )
        try:
            raw = self.brain.chat([{"role": "user", "content": prompt}], max_new_tokens=220, temperature=0.3)
        except Exception:
            return []
        if not raw:
            return []
        steps: List[str] = []
        for ln in str(raw).splitlines():
            ln = ln.strip().strip("*#-• ")
            if not ln:
                continue
            if ln.lower().startswith(("plan:", "here is", "here's", "sure", "certainly", "confirm?")):
                continue
            ln = re.sub(r"^\d{1,2}\s*[.)]\s*", "", ln).lstrip("-•* ").strip()
            if len(ln) >= 6:
                steps.append(shorten(ln, 150))
            if len(steps) >= 6:
                break
        return steps

    def draft_plan(self, user_request: str, answers: dict, skill=None, language: Optional[str] = None, learning=None) -> str:
        """Draft a human-readable plan for the confirmation step. Executes nothing."""
        language = language or detect_language(user_request)
        answers = answers or {}
        steps = self._llm_plan(user_request, answers, skill, language)
        if len(steps) < 2:
            steps = self._heuristic_steps(user_request, answers, skill, learning)

        lines = [f"Task: {shorten(' '.join(str(user_request or '').split()), 90)}"]
        for i, step in enumerate(steps, 1):
            lines.append(f"{i}. {step}")
        lines.append("Confirm? (yes / no)")
        return "\n".join(lines)
