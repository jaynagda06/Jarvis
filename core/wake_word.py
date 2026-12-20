"""
WakeWordListener — openWakeWord based always-local wake word detection.
No API key, no subscription, no cloud. Runs on CPU via ONNX Runtime.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

try:
    from openwakeword.model import Model
    import numpy as np
    import pyaudio
except ImportError as exc:
    Model = None  # type: ignore
    np = None  # type: ignore
    pyaudio = None  # type: ignore
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


class WakeWordListener:
    def __init__(self, config: dict, on_wake_word: Callable[[str], None]):
        self.config = config or {}
        self.on_wake_word = on_wake_word
        self.wake_words = self.config.get("wake_words", ["jarvis", "hey jarvis"])
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._model = None
        self._stream = None
        self._pa = None

        if _IMPORT_ERROR is not None:
            print(f"[WakeWord] Dependencies missing: {_IMPORT_ERROR}")
            print("[WakeWord] Run: pip install -r requirements.txt")

    def _init_model(self) -> bool:
        if Model is None:
            return False
        try:
            # openWakeWord downloads bundled pre-trained models on first use.
            # For custom keywords, place .onnx files in models/wake_words/ and pass their paths.
            self._model = Model(wakeword_models=[])  # empty = use bundled defaults
            print("[WakeWord] openWakeWord model initialized.")
            return True
        except Exception as e:
            print(f"[WakeWord] Failed to initialize model: {e}")
            return False

    def _init_audio(self) -> bool:
        if pyaudio is None:
            return False
        try:
            self._pa = pyaudio.PyAudio()
            self._stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=16000,
                input=True,
                frames_per_buffer=1280,
            )
            return True
        except Exception as e:
            print(f"[WakeWord] Audio init failed: {e}")
            return False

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
                audio_data = self._stream.read(1280, exception_on_overflow=False)
                samples = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0

                prediction = self._model.predict(samples)
                # openWakeWord returns dict {model_name: confidence}
                for model_name, confidence in prediction.items():
                    if confidence > 0.5:  # tunable threshold
                        # Map model name to a friendly keyword if possible
                        keyword = model_name
                        for ww in self.wake_words:
                            if ww.lower() in model_name.lower():
                                keyword = ww
                                break
                        self.on_wake_word(keyword)
                        # Brief cooldown to avoid rapid re-trigger
                        time.sleep(1.5)
                        break
            except Exception as e:
                print(f"[WakeWord] Error in listen loop: {e}")
                time.sleep(0.5)

        self.stop()

    def stop(self):
        self._running = False
        try:
            if self._stream:
                self._stream.stop_stream()
                self._stream.close()
        except Exception:
            pass
        try:
            if self._pa:
                self._pa.terminate()
        except Exception:
            pass

    def start(self):
        self._running = True
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self.listen, daemon=True)
            self._thread.start()
