"""
core/stt.py — offline speech-to-text (faster-whisper + sounddevice).

Optional layer: typed input (the popup) always works; when a microphone and a
cached Whisper model are available, Jarvis also listens after a wake word.

Model sizes: tiny / base / small / medium / large-v3 (config stt.model_size).
faster-whisper downloads the model from Hugging Face the first time it is
used — set `stt.auto_download: true` to allow that (it's the only network use;
everything afterwards is offline). With auto_download false, STT only works if
the model is already cached.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None  # type: ignore

_MODEL_NAMES = {
    "tiny": "Systran/faster-whisper-tiny",
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "base": "Systran/faster-whisper-base",
    "base.en": "Systran/faster-whisper-base.en",
    "small": "Systran/faster-whisper-small",
    "small.en": "Systran/faster-whisper-small.en",
    "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3",
}


def _hf_cache_root() -> Path:
    """Mirror huggingface_hub's cache resolution.

    HF_HUB_CACHE, then HF_HOME/hub, then XDG_CACHE_HOME/huggingface/hub,
    then ~/.cache/huggingface/hub.
    """
    env = os.environ.get("HF_HUB_CACHE")
    if env:
        return Path(env)
    env = os.environ.get("HF_HOME")
    if env:
        return Path(env) / "hub"
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg) / "huggingface" / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def model_cached(model_size: str) -> bool:
    repo = _MODEL_NAMES.get(str(model_size), str(model_size))
    folder = "models--" + repo.replace("/", "--")
    root = _hf_cache_root() / folder
    if not root.exists():
        # also check the legacy whisper cache locations used by faster-whisper
        alt = Path.home() / ".cache" / "whisper"
        return alt.exists() and any(alt.glob(f"*{model_size}*"))
    for snap in (root / "snapshots").glob("*"):
        if any(snap.glob("model.bin")):
            return True
    return False


class JarvisSTT:
    def __init__(self, config: dict, on_log=None):
        self.config = config or {}
        scfg = self.config.get("stt", {}) or {}
        self.enabled = bool(scfg.get("enabled", True))
        self.model_size = str(scfg.get("model_size", "small") or "small")
        self.language = str(scfg.get("language", "auto") or "auto").lower()
        self.compute_type = str(scfg.get("compute_type", "int8") or "int8")
        self.silence_s = float(scfg.get("silence_s", 0.9) or 0.9)
        self.max_record_s = float(scfg.get("max_record_s", 14) or 14)
        self.start_timeout_s = float(scfg.get("start_timeout_s", 5) or 5)
        self.auto_download = bool(scfg.get("auto_download", False))
        self._on_log = on_log or (lambda m: None)
        self._model = None
        self._load_lock = threading.Lock()
        self._load_failed = False
        self._warned = ""

    def _deps(self):
        try:
            import sounddevice as sd  # type: ignore
            import numpy as _np  # type: ignore
            from faster_whisper import WhisperModel  # type: ignore
        except Exception as exc:  # noqa: BLE001
            return None, None, None, exc
        return sd, _np, WhisperModel, None

    @property
    def available(self) -> bool:
        if not self.enabled or self._load_failed:
            return False
        sd, _np, WhisperModel, exc = self._deps()
        if exc is not None:
            return False
        if self._model is not None:
            return True
        if model_cached(self.model_size) or self.auto_download:
            return True
        return False

    def status(self) -> str:
        if not self.enabled:
            return "disabled"
        if not self.available:
            if self._deps()[3] is not None:
                return "unavailable (pip install faster-whisper sounddevice numpy)"
            return f"model '{self.model_size}' not downloaded (set stt.auto_download or run tools/setup_stt.py)"
        return f"faster-whisper {self.model_size} ({self.compute_type})"

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:
                return self._model
            sd, _np, WhisperModel, exc = self._deps()
            if exc is not None or WhisperModel is None:
                self._load_failed = True
                self._on_log(f"[STT] unavailable: {exc}")
                return None
            if not model_cached(self.model_size) and not self.auto_download:
                self._warned = "model-not-cached"
                self._on_log(f"[STT] Whisper model '{self.model_size}' is not downloaded — typed input will be used. Run tools/setup_stt.py to fetch it.")
                return None
            try:
                self._on_log(f"[STT] Loading faster-whisper '{self.model_size}' ({self.compute_type})...")
                self._model = WhisperModel(self.model_size, device="cpu", compute_type=self.compute_type)
                self._on_log("[STT] Whisper ready.")
            except Exception as load_exc:  # noqa: BLE001
                self._load_failed = True
                self._on_log(f"[STT] Failed to load Whisper: {load_exc}")
                return None
            return self._model

    # -- recording --------------------------------------------------------
    def _record(self):
        sd, np_, _wm, exc = self._deps()
        if exc is not None:
            return None
        sr = 16000
        block = 800  # 50 ms
        frames = []
        speaking = False
        silence_blocks = 0
        total_blocks = 0
        max_blocks = int(self.max_record_s * sr / block)
        start_blocks = int(self.start_timeout_s * sr / block)
        silence_limit = max(1, int(self.silence_s * sr / block))
        try:
            with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=block) as stream:
                while True:
                    data, _overflow = stream.read(block)
                    chunk = np_.asarray(data, dtype=np_.float32).reshape(-1)
                    frames.append(chunk.copy())
                    total_blocks += 1
                    rms = float(np_.sqrt(np_.mean(chunk * chunk))) if chunk.size else 0.0
                    if not speaking:
                        # trim leading silence to keep only ~0.25 s of pre-roll
                        if rms > 0.012:
                            speaking = True
                            # keep the few blocks before onset
                            frames = frames[-6:]
                        elif total_blocks > start_blocks:
                            return None  # never started speaking
                        elif len(frames) > 6:
                            frames = frames[-6:]
                    else:
                        if rms > 0.010:
                            silence_blocks = 0
                        else:
                            silence_blocks += 1
                        if silence_blocks >= silence_limit:
                            break
                    if total_blocks >= max_blocks:
                        break
        except Exception as rec_exc:  # noqa: BLE001
            self._on_log(f"[STT] Microphone error: {rec_exc}")
            return None
        if not speaking or not frames:
            return None
        audio = np_.concatenate(frames)
        if audio.size < int(0.25 * sr):
            return None
        peak = float(np_.max(np_.abs(audio))) if audio.size else 0.0
        if peak < 0.015:
            return None
        return audio

    def listen(self, timeout_s: Optional[float] = None) -> str:
        """Record one utterance and transcribe it. Returns '' when nothing heard."""
        if not self.enabled:
            return ""
        model = self._ensure_model()
        if model is None:
            return ""
        if timeout_s:
            self.start_timeout_s = float(timeout_s)
        audio = self._record()
        if audio is None:
            return ""
        lang = None if self.language in ("auto", "", "none") else self.language
        try:
            segments, _info = model.transcribe(audio, language=lang, beam_size=1, vad_filter=True, condition_on_previous_text=False)
            text = " ".join((seg.text or "").strip() for seg in segments).strip()
        except Exception as exc:  # noqa: BLE001
            self._on_log(f"[STT] Transcription failed: {exc}")
            return ""
        return " ".join(text.split())


def make_stt(config: dict, on_log=None) -> JarvisSTT:
    return JarvisSTT(config, on_log=on_log)
