"""
WakeWordListener - openWakeWord based always-local wake word detection.
No API key, no subscription, no cloud. Runs on CPU via ONNX Runtime.

Audio is captured with sounddevice (same library as STT - no PyAudio needed)
and the "Hey Jarvis" ONNX model is fetched once by `py -3 tools/setup_wake.py`.
Custom ONNX wake-word models placed in models/wake_words/ are used instead
when present.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

try:
    import numpy as np
    import sounddevice as sd
    from openwakeword.model import Model
except ImportError as exc:
    Model = None  # type: ignore
    np = None  # type: ignore
    sd = None  # type: ignore
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CUSTOM_MODEL_DIR = PROJECT_ROOT / "models" / "wake_words"
DEFAULT_WAKE_MODEL = "hey_jarvis_v0.1"
WAKE_THRESHOLD = 0.5
COOLDOWN_S = 1.5


def default_model_paths() -> list[str]:
    """Paths of the bundled 'Hey Jarvis' ONNX model + its feature models.

    Returns an empty list when the model has not been downloaded yet.
    """
    try:
        import openwakeword

        paths = [
            p for p in openwakeword.get_pretrained_model_paths("onnx")
            if DEFAULT_WAKE_MODEL.split("_v")[0] in os.path.basename(p)
        ]
        if not paths or not all(os.path.exists(p) for p in paths):
            return []
        model_dir = os.path.dirname(paths[0])
        for helper in ("embedding_model.onnx", "melspectrogram.onnx"):
            if not os.path.exists(os.path.join(model_dir, helper)):
                return []
        return paths
    except Exception:
        return []


class WakeWordListener:
    def __init__(self, config: dict, on_wake_word: Callable[[str], None]):
        self.config = config or {}
        self.on_wake_word = on_wake_word
        self.wake_words = self.config.get("wake_words", ["jarvis", "hey jarvis"])
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._model = None
        self._stream = None

        if _IMPORT_ERROR is not None:
            print(f"[WakeWord] Dependencies missing: {_IMPORT_ERROR}")
            print("[WakeWord] Run: py -3 -m pip install -r requirements.txt")

    def _model_paths(self) -> list[str]:
        try:
            custom = sorted(str(p) for p in CUSTOM_MODEL_DIR.glob("*.onnx"))
        except Exception:
            custom = []
        if custom:
            return custom
        return default_model_paths()

    def _init_model(self) -> bool:
        if Model is None:
            return False
        paths = self._model_paths()
        if not paths:
            print("[WakeWord] Model files missing - run: py -3 tools/setup_wake.py")
            return False
        try:
            self._model = Model(wakeword_models=paths, inference_framework="onnx")
            names = list(getattr(self._model, "models", {}) or {}) or [os.path.basename(p) for p in paths]
            print("[WakeWord] openWakeWord ready: " + ", ".join(names))
            return True
        except Exception as e:
            print(f"[WakeWord] Failed to initialize model: {e}")
            self._model = None
            return False

    def _init_audio(self) -> bool:
        if sd is None:
            return False
        try:
            self._stream = sd.InputStream(
                samplerate=16000,
                channels=1,
                dtype="int16",
                blocksize=1280,  # 80 ms frame - what openWakeWord expects
            )
            self._stream.start()
            return True
        except Exception as e:
            print(f"[WakeWord] Audio init failed: {e}")
            try:
                if self._stream is not None:
                    self._stream.close()
            except Exception:
                pass
            self._stream = None
            return False

    def _drain(self, seconds: float) -> None:
        """Keep reading (and discarding) audio during the cooldown so the
        buffered tail of the wake phrase cannot trigger a second time."""
        end = time.time() + seconds
        while self._running and time.time() < end:
            try:
                self._stream.read(1280)
            except Exception:
                return

    def listen(self):
        """Blocking loop. Runs in a background thread."""
        if not self._init_model():
            print("[WakeWord] Running in stub mode (no detection).")
            while self._running:
                time.sleep(1)
            return

        if not self._init_audio():
            print("[WakeWord] Audio unavailable. Running in stub mode.")
            while self._running:
                time.sleep(1)
            return

        print("[WakeWord] Listening for wake words: " + ", ".join(self.wake_words))

        while self._running:
            try:
                audio_data, _overflow = self._stream.read(1280)
                samples = np.asarray(audio_data, dtype=np.int16).reshape(-1)

                prediction = self._model.predict(samples)
                # openWakeWord returns dict {model_name: confidence}
                for model_name, confidence in prediction.items():
                    if confidence > WAKE_THRESHOLD:
                        # Map model name to a friendly keyword if possible
                        keyword = model_name
                        low_name = str(model_name).lower()
                        for ww in self.wake_words:
                            if ww.lower() in low_name or ww.lower().replace(" ", "_") in low_name:
                                keyword = ww
                                break
                        self.on_wake_word(keyword)
                        # Cooldown: drain audio instead of sleeping, then reset the model
                        self._drain(COOLDOWN_S)
                        try:
                            self._model.reset()
                        except Exception:
                            pass
                        break
            except Exception as e:
                if not self._running:
                    break
                print(f"[WakeWord] Error in listen loop: {e}")
                time.sleep(0.5)

        self.stop()

    def stop(self):
        self._running = False
        try:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
        except Exception:
            pass
        self._stream = None

    def start(self):
        self._running = True
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self.listen, daemon=True)
            self._thread.start()
