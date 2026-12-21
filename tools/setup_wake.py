"""Download the openWakeWord "Hey Jarvis" model (ONNX) for local wake-word detection.

Run: py -3 tools/setup_wake.py          # download if missing (~6 MB)
     py -3 tools/setup_wake.py --check  # status only
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    check = "--check" in sys.argv
    try:
        import openwakeword  # noqa: F401
        from openwakeword.utils import download_models
        from core.wake_word import DEFAULT_WAKE_MODEL, default_model_paths
    except ImportError as exc:
        print(f"[wake] openwakeword is not installed ({exc}). Run: py -3 -m pip install -r requirements.txt")
        return 1

    paths = default_model_paths()
    if check:
        if paths:
            print(f"[wake] model: {DEFAULT_WAKE_MODEL} (ONNX) - ready ({os.path.dirname(paths[0])})")
            return 0
        print(f"[wake] model: {DEFAULT_WAKE_MODEL} (ONNX) - NOT downloaded. Run: py -3 tools/setup_wake.py")
        return 1

    if not paths:
        print("[wake] Downloading openWakeWord models (hey_jarvis + feature models)...")
        download_models(model_names=[DEFAULT_WAKE_MODEL])
    paths = default_model_paths()
    if paths:
        print(f"[wake] model: {DEFAULT_WAKE_MODEL} (ONNX) - ready ({os.path.dirname(paths[0])})")
        return 0
    print("[wake] Download did not complete. Check your connection and try again.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
