"""
tools/demo_flow.py — scripted end-to-end walkthrough of Jarvis's conversational
flow, without a microphone, speakers or manual typing.

It drives the real core.agent.JarvisAgent with a ScriptedUI (auto-answers the
popups from a list) and a silent MockVoice, printing every state change,
question, plan, confirmation and spoken reply, and asserting the behaviour.

Usage:
    py -3 tools/demo_flow.py                 # offline scenarios (Blender in dry-run, mock LLM)
    py -3 tools/demo_flow.py --live-web      # also run real web-research + real self-learning
    py -3 tools/demo_flow.py --only pencil   # single scenario by name
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from core.agent import JarvisAgent  # noqa: E402
from core.skills import SkillLibrary  # noqa: E402
from core.web_learner import SkillLearner, WebResearcher  # noqa: E402


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------
class ScriptedUI:
    """Mimics PillOverlay: every popup request is answered from a script list."""

    def __init__(self, answers: list[str], agent_ref=None):
        self.answers = deque(answers)
        self.agent_ref = agent_ref
        self.log: list[tuple] = []
        self.prompts: list[str] = []
        self.states: list[str] = []
        self.texts: list[tuple[str, str]] = []
        self.spoken: list[str] = []
        self.state = "idle"
        self.text = ""
        self.sub = ""
        self._done = threading.Event()
        self.on_text_input = None
        self.on_activate = None
        self.on_input_cancel = None
        self.root = self
        self.exhausted = False

    # -- PillOverlay API --------------------------------------------------
    def set_state(self, state: str) -> None:
        self.state = state
        self.states.append(state)
        self.log.append(("state", state))
        if state == "idle":
            self._done.set()

    def set_text(self, text: str, subtext: str = "") -> None:
        self.text, self.sub = text, subtext
        self.texts.append((text, subtext))
        self.log.append(("text", text, subtext))

    def set_amplitude(self, level: float) -> None:
        pass

    def ask_input(self, prompt: str = "", placeholder: str = "") -> None:
        self.prompts.append(prompt)
        self.log.append(("ask", prompt, placeholder))
        ans = self.answers.popleft() if self.answers else "cancel"
        if not self.answers:
            self.exhausted = True
        self.log.append(("answer", ans))
        threading.Timer(0.01, lambda: self.agent_ref.inbox.put(("text", ans))).start()

    def close_input(self) -> None:
        pass

    def show(self) -> None:
        pass

    def destroy(self) -> None:
        pass

    def mainloop(self) -> None:
        pass

    # -- helpers ----------------------------------------------------------
    def reset_capture(self, answers: list[str]) -> None:
        self.answers = deque(answers)
        self.prompts.clear()
        self.states.clear()
        self.texts.clear()
        self.log.clear()
        self.exhausted = False
        self._done.clear()

    def final_texts(self, n: int = 3) -> list[str]:
        out = []
        for text, sub in self.texts[-n:]:
            out.append(text)
        return out


class MockVoice:
    available = False

    def speak(self, *a, **k):
        return False

    def stop(self):
        pass

    def describe(self):
        return "mock (silent)"


class _MockSpeechUI(ScriptedUI):
    """Records what would have been spoken: `_say` shows the text in the pill."""


class MockBrain:
    available = True

    def __init__(self, response: str = ""):
        self.response = response
        self.calls = 0

    def chat(self, messages, system=None, **kw):
        self.calls += 1
        if callable(self.response):
            return self.response(messages, system)
        return self.response


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------
def load_base_config() -> dict:
    with open(ROOT / "config.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def make_agent(config: dict, answers: list[str], brain=None):
    ui = ScriptedUI(answers)
    agent = JarvisAgent(
        config,
        ui=ui,
        voice=MockVoice(),
        brain=brain,
        stt=None,
        wake_listener=None,
        start_console=False,
    )
    ui.agent_ref = agent
    agent.greet_on_start = False
    return agent, ui


def start_worker(agent: JarvisAgent):
    agent._running = True
    th = threading.Thread(target=agent._worker_main, name="demo-worker", daemon=True)
    th.start()
    time.sleep(0.05)
    return th


def run_request(agent: JarvisAgent, ui: ScriptedUI, request: str, answers: list[str], timeout: float = 60.0) -> bool:
    """Send one request and wait until the interaction settles back to idle."""
    ui.reset_capture(answers)
    # give the worker a moment, then submit
    agent.inbox.put(("text", request))
    deadline = time.time() + timeout
    time.sleep(0.15)
    while time.time() < deadline:
        if not agent.busy and not agent.inbox.qsize():
            time.sleep(0.15)
            if not agent.busy and not agent.inbox.qsize():
                return True
        time.sleep(0.05)
    return False


def show_result(name: str, ui: ScriptedUI, agent: JarvisAgent, expect_questions: bool = True) -> None:
    print(f"\n{'=' * 78}\nSCENARIO: {name}\n{'=' * 78}")
    q = 0
    for kind, *rest in ui.log:
        if kind == "ask":
            q += 1
            print(f"  [popup {q}] {rest[0][:160]}")
        elif kind == "answer":
            print(f"      -> typed: {rest[0]!r}")
        elif kind == "state" and rest[0] in ("listening", "thinking", "speaking", "awaiting_answer", "idle"):
            pass
    print("  states:", " -> ".join(dict.fromkeys(ui.states)))
    final = ui.texts[-1] if ui.texts else ("", "")
    print("  last pill text:", final[0][:600].replace("\n", " | "))
    if final[1]:
        print("  last subtext  :", final[1][:200])


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
def scenario_pencil(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    config["skills"]["blender"]["dry_run"] = True
    config["skills"]["blender"]["output_dir"] = str(tmp / "blender_out")
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "design a 3D model of a pencil", [
        "classic hexagonal pencil, 19 cm, yellow body with a pink eraser",
        "yellow lacquer and pink eraser, classic 19 cm size",
        "detailed, with a bevelled ferrule",
        "yes, save the .blend and a preview render; no need to open the window",
        "yes",
    ])
    show_result("Design a 3D model of a pencil in Blender (dry-run: script only)", ui, agent)
    n_q = len(ui.prompts) - 1  # last prompt is the confirmation
    scripts = list((tmp / "blender_out").glob("pencil_*/script.py"))
    passed = ok and 2 <= n_q <= 5 and bool(scripts) and "Dry run complete" in ui.texts[-1][0]
    if scripts:
        code = scripts[0].read_text(encoding="utf-8")
        import ast
        try:
            ast.parse(code)
            print(f"  generated script: {scripts[0].name} ({len(code)} chars, valid Python, {code.count('primitive_')} primitives calls)")
        except SyntaxError as exc:
            print("  generated script SyntaxError:", exc)
            passed = False
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_payment(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "please make a payment on my credit card and enter the CVV", [])
    show_result("Payment / banking request is hard-blocked", ui, agent)
    passed = ok and len(ui.prompts) == 0 and "can't help with payments" in ui.texts[-1][0]
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_unknown_denied(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    config["memory"]["skills_dir"] = str(tmp / "skills_denied")
    Path(config["memory"]["skills_dir"]).mkdir(parents=True, exist_ok=True)
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "write a haiku about the monsoon in Mumbai", [
        "about the first rain after summer, gentle and hopeful",
        "three lines, simple words",
        "no particular preference — gentle and hopeful",
        "no",
    ])
    show_result("Unknown task, internet permission denied", ui, agent)
    passed = ok and any("Allow internet for this task?" in p for p in ui.prompts) and "Internet stays off" in ui.texts[-1][0]
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_system_info(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "check my pc specs", ["full report please, including Jarvis status", "just what's relevant", "yes"])
    show_result("Built-in skill: system info", ui, agent)
    last = ui.texts[-1][0]
    passed = ok and "CPU:" in last and "Logical" not in last[:0]
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_custom_mock_llm(tmp: Path) -> bool:
    """Unknown task + mock LLM: learns a runnable skill, asks confirmation, runs it."""
    config = copy.deepcopy(load_base_config())
    config["memory"]["skills_dir"] = str(tmp / "skills_llm")
    Path(config["memory"]["skills_dir"]).mkdir(parents=True, exist_ok=True)
    config["learning"]["cache_dir"] = str(tmp / "cache_llm")

    code = "\n".join([
        "import _sdk",
        "",
        "def run(inp):",
        "    text = _sdk.answer_text(inp)",
        "    words = len(text.split())",
        "    _sdk.emit_progress('Counting words...')",
        "    return {'ok': True, 'message': f'That text has {words} words.', 'data': {'words': words}}",
        "",
        "if __name__ == '__main__':",
        "    _sdk.main(run)",
        "",
    ])

    def responder(messages, system):
        # skill synthesis request -> JSON skill; other prompts -> simple text
        if system and "skill author" in system:
            return json.dumps({
                "name": "Word Count Tool", "slug": "word_count_tool",
                "description": "Counts words in a piece of text.",
                "triggers": ["word count", "count the words", "how many words"],
                "keywords": ["words", "count", "text"],
                "questions": ["Which text should I count?", "Should I include numbers and punctuation as words?"],
                "plan_steps": ["Take the text you provided", "Count the words", "Report the total"],
                "requires_internet": False,
                "notes_markdown": "Split the text on whitespace and count the tokens.",
                "code": code,
            })
        return ""

    brain = MockBrain(responder)
    agent, ui = make_agent(config, [], brain=brain)
    # Seed the search/page cache so the learn step needs no network at all.
    import hashlib

    def _h(s: str) -> str:
        return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:20]

    req_text = "count the words in: the quick brown fox jumps over the lazy dog"
    page_url = "https://docs.python.org/3/library/stdtypes.html"
    res = WebResearcher(config, permitted=True)

    def _seed_search(query: str) -> None:
        res._write_cache(res.cache_dir / f"search_{res.backend}_{_h(query.lower())}.json", {
            "query": query, "time": time.time(), "results": [
                {"title": "Word counting in Python", "url": page_url,
                 "snippet": "str.split() splits on whitespace; len() counts the words.", "query": query}
            ]})

    for seed_q in [*agent.learner.plan_queries(req_text), req_text]:
        _seed_search(seed_q)
    res._write_cache(res.cache_dir / f"page_{_h(page_url)}.json", {
        "url": page_url, "title": "Built-in Types — Python docs", "time": time.time(),
        "text": "str.split(sep=None, maxsplit=-1) returns a list of the words in the string, using sep as the delimiter string. If sep is not specified, runs of consecutive whitespace are regarded as a single separator."})

    th = start_worker(agent)
    ok = run_request(agent, ui, req_text, [
        "the quick brown fox jumps over the lazy dog",
        "no, words only",
        "no particular preference",
        "yes",
        "yes",
    ])
    show_result("Unknown task + local LLM (mock): self-learns a runnable skill, confirms, executes", ui, agent)
    saved = Path(config["memory"]["skills_dir"]) / "count_the_words_in_the_quick_brown" / "skill.yaml"
    learned_files = list(Path(config["memory"]["skills_dir"]).glob("*/steps.py"))
    last = ui.texts[-1][0]
    passed = ok and bool(learned_files) and "words" in last and any("research" in t[0].lower() or "saved a new runnable skill" in t[0] for t in ui.texts)
    print("  learned skill files:", [str(p.relative_to(tmp)) for p in learned_files])
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_web_research(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    config["learning"]["cache_dir"] = str(tmp / "cache_web")
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "search the web for what the Python programming language is used for", [
        "a short summary with sources is fine",
        "official sources, no recency needed",
        "no need to save anything special",
        "yes",
        "yes",
    ], timeout=120)
    show_result("Built-in skill: web research (asks internet permission first)", ui, agent)
    asks = ui.prompts
    last = ui.texts[-1][0]
    notes = list((Path(config["learning"]["cache_dir"]) / "research").glob("*.md"))
    passed = (
        ok
        and any("Allow internet for this task?" in p for p in asks)
        and bool(notes)
        and "unreachable" not in last.lower()
        and "i found some pages" not in last.lower()
        and len(last) > 60
    )
    print("  notes file:", [p.name for p in notes])
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_learn_no_llm(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    config["memory"]["skills_dir"] = str(tmp / "skills_knowledge")
    Path(config["memory"]["skills_dir"]).mkdir(parents=True, exist_ok=True)
    config["learning"]["cache_dir"] = str(tmp / "cache_knowledge")
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "how do I resize an image in python", [
        "using Pillow on Windows, just the basic method",
        "keep the aspect ratio",
        "yes",
        "yes",
        "yes, please confirm",
    ], timeout=120)
    show_result("Unknown task, no LLM: researches the web and saves a knowledge draft", ui, agent)
    drafts = list(Path(config["memory"]["skills_dir"]).glob("*/NOTES.md"))
    last = ui.texts[-1][0]
    passed = ok and bool(drafts) and ("knowledge draft" in last)
    print("  saved drafts:", [str(p.relative_to(tmp)) for p in drafts])
    print("  RESULT:", "PASS" if passed else "FAIL")
    agent.request_shutdown()
    th.join(timeout=2)
    return passed


def scenario_cancel_and_self_decide(tmp: Path) -> bool:
    config = copy.deepcopy(load_base_config())
    config["skills"]["blender"]["dry_run"] = True
    config["skills"]["blender"]["output_dir"] = str(tmp / "blender_out2")
    agent, ui = make_agent(config, [])
    th = start_worker(agent)
    ok = run_request(agent, ui, "make a 3D model of a mug", ["assume it yourself", "yes"])
    show_result("Cross-question answered with 'assume it yourself' -> skips the rest and proceeds", ui, agent)
    n_ask = len(ui.prompts)
    passed = ok and n_ask == 2 and any("assume" in t[0].lower() or "judgement" in t[0].lower() for t in ui.texts)
    print(f"  popups asked: {n_ask} (1 question + 1 confirmation)")
    print("  RESULT:", "PASS" if passed else "FAIL")
    # cancel at confirmation
    ok2 = run_request(agent, ui, "design a 3D model of a dice", ["blue translucent style", "normal size", "simple", "cancel"])
    print("\n  -- second interaction: user types 'cancel' at the question -> cancelled")
    passed2 = ok2 and "Cancelled" in " ".join(ui.texts[-1]) or (ok2 and "cancelled" in ui.texts[-1][0].lower())
    last_txt = ui.texts[-1][0].lower()
    passed2 = ok2 and "cancel" in last_txt
    print("  last pill text:", ui.texts[-1][0][:120])
    agent.request_shutdown()
    th.join(timeout=2)
    return passed and passed2


def main() -> int:
    # Windows pipes default to cp1252, which cannot print em-dashes / arrows
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--live-web", action="store_true", help="also run real web scenarios")
    ap.add_argument("--only", default="", help="run only the named scenario")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="jarvis_demo_"))
    print("[demo] scratch dir:", tmp)
    results: dict[str, bool] = {}
    scenarios = [
        ("pencil", scenario_pencil),
        ("payment", scenario_payment),
        ("unknown_denied", scenario_unknown_denied),
        ("system_info", scenario_system_info),
        ("mock_llm", scenario_custom_mock_llm),
        ("cancel", scenario_cancel_and_self_decide),
    ]
    if args.live_web:
        scenarios += [("web_research", scenario_web_research), ("learn_no_llm", scenario_learn_no_llm)]
    for name, fn in scenarios:
        if args.only and args.only != name:
            continue
        try:
            results[name] = bool(fn(tmp))
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            results[name] = False
            print(f"  scenario {name} crashed: {exc}")

    print("\n" + "=" * 78)
    print("SUMMARY")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print("  scratch dir kept for inspection:", tmp)
    return 0 if all(results.values()) and results else 1


if __name__ == "__main__":
    raise SystemExit(main())
