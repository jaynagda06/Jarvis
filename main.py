"""
Jarvis — Offline Personal AI Agent
Entry point. Thin wiring: loads config.yaml, builds the JarvisAgent and starts
it (holographic capsule UI + wake-word listener + voice).

Run: py -3 main.py
"""

from __future__ import annotations

import signal
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import yaml  # noqa: E402

from core.agent import JarvisAgent  # noqa: E402

_agent: JarvisAgent | None = None


def load_config(path: Path) -> dict:
    if not path.exists():
        print(f"[WARN] Config not found at {path}. Using defaults.")
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _handle_signal(signum, frame) -> None:  # noqa: ARG001
    if _agent is not None:
        _agent.request_shutdown()


def main(argv: list[str] | None = None) -> int:
    global _agent
    args = list(sys.argv[1:] if argv is None else argv)
    config_path = Path(args[0]) if args else PROJECT_ROOT / "config.yaml"
    if not config_path.is_absolute():
        config_path = (PROJECT_ROOT / config_path).resolve()
    config = load_config(config_path)

    try:
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
    except Exception:
        pass

    _agent = JarvisAgent(config)
    try:
        _agent.start()
    except KeyboardInterrupt:
        _agent.request_shutdown()
        _agent.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
