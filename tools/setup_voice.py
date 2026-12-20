"""
tools/setup_voice.py — one-time download of Jarvis's JARVIS-style voice.

Downloads the community-trained Piper voice `jgkawell/jarvis` (MIT) — a British
male neural voice fine-tuned to sound like Iron Man's J.A.R.V.I.S. — into
models/piper/jarvis/, then synthesises a demo line to logs/voice/ so you can
hear it. Everything runs offline after this.

Usage:
    py -3 tools/setup_voice.py              # JARVIS high-quality voice (109 MB)
    py -3 tools/setup_voice.py --play       # ...and play the demo line
    py -3 tools/setup_voice.py --hindi      # also fetch the Hindi voice (pratham)
    py -3 tools/setup_voice.py --quality medium
    py -3 tools/setup_voice.py --check      # only report what is installed
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from core.tts import JarvisVoice, ensure_jarvis_voice, voice_paths  # noqa: E402

DEMO_LINE = (
    "Good evening, sir. All systems are online. "
    "I am Jarvis, your personal assistant. How may I be of service?"
)


def load_config() -> dict:
    with open(ROOT / "config.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main() -> int:
    ap = argparse.ArgumentParser(description="Download Jarvis's JARVIS-style voice")
    ap.add_argument("--quality", choices=["high", "medium"], default="high")
    ap.add_argument("--hindi", action="store_true", help="also download the Hindi voice")
    ap.add_argument("--play", action="store_true", help="play the demo line")
    ap.add_argument("--check", action="store_true", help="only report status")
    args = ap.parse_args()

    config = load_config()
    model, cfg = voice_paths(config)
    print(f"[voice] JARVIS model target: {model}")
    print(f"[voice] config target:       {cfg}")

    if args.check:
        print(f"[voice] model present: {model.exists()}  config present: {cfg.exists()}")
    else:
        last = {"t": 0.0}

        def progress(name: str, done: int, total: int) -> None:
            now = time.perf_counter()
            if now - last["t"] < 0.2 and done != total:
                return
            last["t"] = now
            if total:
                pct = 100.0 * done / total
                mb = done / (1024 * 1024)
                tot = total / (1024 * 1024)
                sys.stdout.write(f"\r[voice] {name}: {mb:5.1f}/{tot:5.1f} MB ({pct:5.1f}%)")
            else:
                sys.stdout.write(f"\r[voice] {name}: {done / (1024 * 1024):5.1f} MB")
            sys.stdout.flush()

        try:
            t0 = time.time()
            ensure_jarvis_voice(config, quality=args.quality, hindi=args.hindi, progress=progress)
            print(f"\n[voice] ready in {time.time() - t0:.1f}s")
        except Exception as exc:
            print(f"\n[voice] download failed: {exc}")
            print("[voice] check your internet connection and re-run tools/setup_voice.py")
            return 1

    voice = JarvisVoice(config)
    print(f"[voice] engine: {voice.describe()}")
    if not voice.available:
        print("[voice] no engine available — install piper-tts or use Windows")
        return 1

    out_wav = ROOT / "logs" / "voice" / "jarvis_demo.wav"
    t0 = time.time()
    try:
        voice.synthesize_to_wav(DEMO_LINE, out_wav)
    except Exception as exc:
        print(f"[voice] synthesis failed: {exc}")
        return 1
    from core.tts import wav_envelope
    _env, dur = wav_envelope(out_wav)
    print(f"[voice] demo line synthesised in {(time.time() - t0) * 1000:.0f} ms -> {out_wav} ({dur:.1f}s)")
    if args.play:
        print("[voice] playing...")
        voice.speak(DEMO_LINE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
