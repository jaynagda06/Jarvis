"""
tools/setup_stt.py — one-time download of the offline speech-to-text model.

Jarvis uses faster-whisper (CTranslate2) for speech recognition. The model is
fetched from Hugging Face once, cached locally, and then runs fully offline.
Typed input always works even without this model.

Usage:
    py -3 tools/setup_stt.py                  # fetch the configured stt.model_size
    py -3 tools/setup_stt.py --model base     # fetch another size (tiny/base/small/…)
    py -3 tools/setup_stt.py --selftest       # also synthesize a line and transcribe it
    py -3 tools/setup_stt.py --wav some.wav   # transcribe a 16-bit WAV file
    py -3 tools/setup_stt.py --check          # only report what is installed
"""

from __future__ import annotations

import argparse
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from core.stt import _MODEL_NAMES, model_cached  # noqa: E402

SELFTEST_LINE = "Good evening, sir. All systems are online. Shall we build something today?"


def load_config() -> dict:
    with open(ROOT / "config.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_wav_16k_mono(path: Path):
    """Read a PCM WAV file as 16 kHz mono float32 numpy array (linear resample)."""
    import numpy as np

    with wave.open(str(path), "rb") as w:
        ch = w.getnchannels()
        sw = w.getsampwidth()
        sr = w.getframerate()
        frames = w.readframes(w.getnframes())
    if sw == 2:
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif sw == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported sample width: {sw}")
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != 16000 and data.size > 1:
        n_out = max(1, int(round(data.size * 16000 / sr)))
        x_old = np.linspace(0.0, 1.0, num=data.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
        data = np.interp(x_new, x_old, data).astype(np.float32)
    return data


def transcribe_file(model_size: str, wav_path: Path) -> str:
    from faster_whisper import WhisperModel

    audio = load_wav_16k_mono(wav_path)
    t0 = time.time()
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, _info = model.transcribe(audio, beam_size=1, vad_filter=True, condition_on_previous_text=False)
    text = " ".join((s.text or "").strip() for s in segments).strip()
    print(f"[stt] transcribed {wav_path.name} in {time.time() - t0:.1f}s: {text!r}")
    return text


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Download / test the offline Whisper STT model")
    ap.add_argument("--model", default="", help="model size (default: stt.model_size from config.yaml)")
    ap.add_argument("--check", action="store_true", help="only report status")
    ap.add_argument("--selftest", action="store_true", help="synthesize a line with the Jarvis voice and transcribe it")
    ap.add_argument("--wav", default="", help="transcribe this WAV file after the model is ready")
    args = ap.parse_args()

    config = load_config()
    model_size = (args.model or str((config.get("stt") or {}).get("model_size") or "small")).strip()
    repo = _MODEL_NAMES.get(model_size, model_size)
    print(f"[stt] audio: faster-whisper '{model_size}' ({repo})")

    try:
        import faster_whisper  # noqa: F401
        import sounddevice  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        print(f"[stt] missing dependency: {exc}")
        print("[stt] install with: py -3 -m pip install faster-whisper sounddevice numpy")
        return 1

    cached = model_cached(model_size)
    if args.check:
        print(f"[stt] model cached: {cached}")
        return 0 if cached else 1

    if not cached:
        print("[stt] downloading the model (one-time, needs internet)…")
        t0 = time.time()
        try:
            from huggingface_hub import snapshot_download

            snapshot_download(
                repo_id=repo,
                allow_patterns=[
                    "config.json", "preprocessor_config.json", "model.bin",
                    "tokenizer.json", "vocabulary.*",
                ],
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[stt] download failed: {exc}")
            print("[stt] check your internet connection and re-run tools/setup_stt.py")
            return 1
        cached = model_cached(model_size)
        if not cached:
            print("[stt] download finished but model.bin wasn't found in the Hugging Face cache.")
            return 1
        print(f"[stt] model ready in {time.time() - t0:.1f}s")

    print(f"[stt] model cached: {cached}  ->  speech recognition works offline now.")

    # Optional verification -------------------------------------------------
    wav = Path(args.wav) if args.wav else None
    if args.selftest and wav is None:
        try:
            from core.tts import JarvisVoice

            voice = JarvisVoice(config)
            if not voice.available:
                print("[stt] selftest skipped: no TTS voice available (run tools/setup_voice.py)")
            else:
                wav = ROOT / "logs" / "voice" / "stt_selftest.wav"
                wav.parent.mkdir(parents=True, exist_ok=True)
                voice.synthesize_to_wav(SELFTEST_LINE, wav)
                print(f"[stt] synthesized test line -> {wav}")
        except Exception as exc:  # noqa: BLE001
            print(f"[stt] selftest synthesis failed: {exc}")
            wav = None
    if wav is not None:
        if not wav.exists():
            print(f"[stt] wav not found: {wav}")
            return 1
        try:
            text = transcribe_file(model_size, wav)
        except Exception as exc:  # noqa: BLE001
            print(f"[stt] transcription failed: {exc}")
            return 1
        if args.selftest and wav.name == "stt_selftest.wav":
            print("[stt] selftest result:", "PASS" if text.strip() else "EMPTY TRANSCRIPT")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
