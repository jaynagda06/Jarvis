"""
core/tts.py — JarvisVoice: offline neural text-to-speech in a JARVIS-style
British butler voice.

Engines (config -> tts.engine):
  "auto"   piper (community-trained JARVIS voice) -> sapi (Windows fallback)
  "piper"  Piper ONNX model  (default: jgkawell/jarvis "high", MIT licensed,
           a Piper voice community-trained to sound like Iron Man's J.A.R.V.I.S.)
  "sapi"   Windows System.Speech via PowerShell -> WAV (always available)
  "none"   silent

One-time model download:  py -3 tools/setup_voice.py
Every utterance is synthesised to a WAV in logs/voice/, then played through
winsound while a feeder thread streams the real loudness envelope to the
overlay (so the capsule's waveform dances to Jarvis's actual voice).
"""

from __future__ import annotations

import array
import ctypes
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path
from typing import Callable, Optional

from core.util import sanitize_for_speech

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# ---------------------------------------------------------------------------
# Voice model URLs (one-time download; everything runs offline afterwards)
# ---------------------------------------------------------------------------
JARVIS_VOICE_BASE = "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis"
JARVIS_VOICE_FILES = {
    "high": (f"{JARVIS_VOICE_BASE}/high/jarvis-high.onnx", f"{JARVIS_VOICE_BASE}/high/jarvis-high.onnx.json"),
    "medium": (f"{JARVIS_VOICE_BASE}/medium/jarvis-medium.onnx", f"{JARVIS_VOICE_BASE}/medium/jarvis-medium.onnx.json"),
}
HINDI_VOICE_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/pratham/medium"
HINDI_VOICE_FILES = (
    f"{HINDI_VOICE_BASE}/hi_IN-pratham-medium.onnx",
    f"{HINDI_VOICE_BASE}/hi_IN-pratham-medium.onnx.json",
)

DEFAULT_MODEL_REL = "models/piper/jarvis/jarvis-high.onnx"
DEFAULT_CONFIG_REL = "models/piper/jarvis/jarvis-high.onnx.json"


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _resolve(path_str: str, default_rel: str) -> Path:
    p = Path(path_str) if path_str else _project_root() / default_rel
    return p


def voice_paths(config: dict) -> tuple[Path, Path]:
    tts = (config or {}).get("tts", {}) or {}
    model = _resolve(tts.get("model_path", ""), DEFAULT_MODEL_REL)
    cfg = _resolve(tts.get("config_path", ""), DEFAULT_CONFIG_REL)
    return model, cfg


def download_file(url: str, dest: Path, progress: Optional[Callable[[str, int, int], None]] = None,
                  min_bytes: int = 100_000) -> Path:
    """Download url -> dest (atomic) with optional progress(phase, done, total)."""
    dest = Path(dest)
    if dest.exists() and dest.stat().st_size >= min_bytes:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Jarvis voice setup)", "Accept": "*/*"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last_report = 0.0
        with open(part, "wb") as f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                now = time.perf_counter()
                if progress and (now - last_report > 0.25 or done == total):
                    progress(dest.name, done, total)
                    last_report = now
    if part.stat().st_size < min_bytes:
        try:
            part.unlink()
        except OSError:
            pass
        raise RuntimeError(f"Download too small ({part.stat().st_size if part.exists() else 0} bytes): {url}")
    os.replace(part, dest)
    return dest


def ensure_jarvis_voice(config: dict, quality: str = "high", hindi: bool = False,
                        progress: Optional[Callable[[str, int, int], None]] = None) -> tuple[Path, Path]:
    """Download the JARVIS Piper voice (and optionally the Hindi voice) if missing."""
    model_path, cfg_path = voice_paths(config)
    quality = quality if quality in JARVIS_VOICE_FILES else "high"
    onnx_url, json_url = JARVIS_VOICE_FILES[quality]
    download_file(json_url, cfg_path, progress=progress, min_bytes=1_000)
    download_file(onnx_url, model_path, progress=progress, min_bytes=5_000_000)
    if hindi:
        tts = (config or {}).get("tts", {}) or {}
        hi_model = _resolve(tts.get("hindi_model", ""), "models/piper/hi_IN-pratham-medium.onnx")
        hi_cfg = _resolve(tts.get("hindi_config", ""), "models/piper/hi_IN-pratham-medium.onnx.json")
        download_file(HINDI_VOICE_FILES[1], hi_cfg, progress=progress, min_bytes=1_000)
        download_file(HINDI_VOICE_FILES[0], hi_model, progress=progress, min_bytes=5_000_000)
    return model_path, cfg_path


# ---------------------------------------------------------------------------
# WAV helpers
# ---------------------------------------------------------------------------
def wav_envelope(path: Path, frame_ms: int = 40) -> tuple[list[float], float]:
    """Return (normalised RMS envelope per frame, duration in seconds)."""
    try:
        with wave.open(str(path), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            n = wf.getnframes()
            raw = wf.readframes(n)
        duration = n / float(sr * max(1, ch)) if sr else 0.0
        if sw != 2 or not raw:
            return [0.55] * max(1, int(duration / (frame_ms / 1000.0))), duration
        samples = array.array("h")
        samples.frombytes(raw)
        if sys.byteorder == "big":
            samples.byteswap()
        if ch > 1:
            samples = samples[::ch]
        step = max(1, int(sr * frame_ms / 1000.0))
        vals: list[float] = []
        for i in range(0, len(samples), step):
            chunk = samples[i : i + step]
            if not chunk:
                break
            energy = 0.0
            for v in chunk:
                energy += v * v
            vals.append(math.sqrt(energy / len(chunk)) / 32768.0)
        peak = max(vals) if vals else 0.0
        if peak > 1e-5:
            env = [min(1.0, (v / peak) ** 0.65) for v in vals]
        else:
            env = [0.0 for _ in vals]
        return env, duration
    except Exception:
        return [0.5], 0.3


class _PiperSynth:
    """Thin wrapper around the piper-tts package (lazy import + cache)."""

    def __init__(self) -> None:
        self._mod = None
        self._voices: dict[tuple[str, str], object] = {}
        self._checked = False

    def _load_module(self):
        if self._checked:
            return self._mod
        self._checked = True
        try:
            import piper_tts as mod  # piper-tts >= 1.9 package name
        except Exception:
            try:
                import piper as mod  # older alias
            except Exception:
                mod = None
        self._mod = mod
        return mod

    @property
    def installed(self) -> bool:
        return self._load_module() is not None

    def _voice(self, model: Path, cfg: Path):
        key = (str(model), str(cfg))
        v = self._voices.get(key)
        if v is None:
            mod = self._load_module()
            if mod is None:
                raise RuntimeError("piper-tts is not installed (pip install piper-tts)")
            v = mod.PiperVoice.load(str(model), config_path=str(cfg))
            self._voices[key] = v
        return v

    def synthesize(self, text: str, model: Path, cfg: Path, wav_path: Path, synth_cfg: dict) -> None:
        mod = self._load_module()
        if mod is None:
            raise RuntimeError("piper-tts is not installed (pip install piper-tts)")
        voice = self._voice(model, cfg)
        SynthesisConfig = getattr(mod, "SynthesisConfig", None)
        syn = None
        if SynthesisConfig is not None:
            kwargs = {}
            for key in ("speaker_id", "length_scale", "noise_scale", "noise_w_scale",
                        "sentence_silence", "volume"):
                val = synth_cfg.get(key)
                if val is not None:
                    kwargs[key] = val
            syn = SynthesisConfig(**kwargs)
        with wave.open(str(wav_path), "wb") as wf:
            if syn is not None:
                voice.synthesize_wav(text, wf, syn_config=syn)
            else:
                voice.synthesize_wav(text, wf)


# ---------------------------------------------------------------------------
# JarvisVoice
# ---------------------------------------------------------------------------
class JarvisVoice:
    """Speaks Jarvis's replies with a JARVIS-style British voice."""

    def __init__(self, config: dict, on_log: Optional[Callable[[str], None]] = None):
        self.config = config or {}
        self.tts_cfg = self.config.get("tts", {}) or {}
        self.enabled = bool(self.tts_cfg.get("enabled", True))
        self.engine_pref = str(self.tts_cfg.get("engine", "auto") or "auto").lower()
        self.sapi_voice = str(self.tts_cfg.get("sapi_voice", "") or "").strip()
        self._piper = _PiperSynth()
        self._on_log = on_log or (lambda msg: print(msg, flush=True))
        self._resolved: Optional[str] = None
        self._lock = threading.Lock()
        self._speaking = False
        self._stop_event = threading.Event()
        self._warned_missing_model = False
        root = _project_root()
        log_dir = self.tts_cfg.get("log_dir") or str(Path(self.config.get("memory", {}).get("task_log_path", root / "logs" / "task_log.jsonl")).parent / "voice")
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._seq = 0
        self._voice_cache: dict[str, object] = {}

    # -- engine selection ---------------------------------------------------
    def _piper_model_ok(self) -> bool:
        model, cfg = voice_paths(self.config)
        return model.exists() and cfg.exists() and self._piper.installed

    def _resolve_engine(self) -> str:
        if self._resolved is not None:
            return self._resolved
        if not self.enabled or self.engine_pref == "none":
            self._resolved = "none"
            return self._resolved
        if self.engine_pref in ("auto", "piper"):
            if self._piper_model_ok():
                self._resolved = "piper"
                return self._resolved
            if self.engine_pref == "piper":
                self._log("[Voice] Piper model not found — run: py -3 tools/setup_voice.py (falling back to Windows SAPI)")
        if self.engine_pref in ("auto", "piper", "sapi"):
            self._resolved = "sapi" if os.name == "nt" else "none"
        else:
            self._resolved = "none"
        return self._resolved

    @property
    def engine(self) -> str:
        return self._resolve_engine()

    @property
    def available(self) -> bool:
        return self.engine != "none"

    def describe(self) -> str:
        eng = self.engine
        if eng == "piper":
            model, _ = voice_paths(self.config)
            return f"piper ({model.name})"
        if eng == "sapi":
            return "Windows SAPI (fallback voice)"
        return "none"

    def _log(self, msg: str) -> None:
        try:
            self._on_log(msg)
        except Exception:
            pass

    # -- synthesis ----------------------------------------------------------
    def _synth_config(self) -> dict:
        cfg = self.tts_cfg

        def f(key: str, default: float) -> float:
            try:
                v = cfg.get(key, default)
                return float(v) if v is not None else default
            except (TypeError, ValueError):
                return default

        return {
            "length_scale": f("length_scale", 1.0),
            "noise_scale": f("noise_scale", 0.667),
            "noise_w_scale": f("noise_w_scale", 0.8),
            "sentence_silence": f("sentence_silence", 0.2),
            "volume": f("volume", 1.0),
            "speaker_id": cfg.get("speaker_id"),
        }

    def _pick_model_for_text(self, text: str) -> tuple[Path, Path, str]:
        model, cfg = voice_paths(self.config)
        # Devanagari text -> Hindi voice if its model is installed
        if any("\u0900" <= ch <= "\u097F" for ch in text):
            hi_model = _resolve(self.tts_cfg.get("hindi_model", ""), "models/piper/hi_IN-pratham-medium.onnx")
            hi_cfg = _resolve(self.tts_cfg.get("hindi_config", ""), "models/piper/hi_IN-pratham-medium.onnx.json")
            if hi_model.exists() and hi_cfg.exists():
                return hi_model, hi_cfg, "hindi"
        return model, cfg, "jarvis"

    def _new_wav_path(self) -> Path:
        self._seq += 1
        return self.log_dir / f"say_{int(time.time() * 1000)}_{self._seq % 1000:03d}.wav"

    def _cleanup_old_wavs(self, keep: int = 24) -> None:
        try:
            files = sorted(self.log_dir.glob("say_*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
            for p in files[keep:]:
                try:
                    p.unlink()
                except OSError:
                    pass
            for p in self.log_dir.glob("say_*.txt"):
                try:
                    if time.time() - p.stat().st_mtime > 600:
                        p.unlink()
                except OSError:
                    pass
        except Exception:
            pass

    def synthesize_to_wav(self, text: str, wav_path: Optional[Path] = None) -> Path:
        """Synthesise text to a WAV file (no playback). Used by tools/tests."""
        spoken = sanitize_for_speech(text)
        if not spoken:
            raise ValueError("empty text")
        wav_path = Path(wav_path) if wav_path else self._new_wav_path()
        wav_path.parent.mkdir(parents=True, exist_ok=True)
        engine = self.engine
        if engine == "piper":
            model, cfg, _ = self._pick_model_for_text(spoken)
            self._piper.synthesize(spoken, model, cfg, wav_path, self._synth_config())
        elif engine == "sapi":
            self._sapi_synthesize(spoken, wav_path)
        else:
            raise RuntimeError("No speech engine available")
        return wav_path

    # -- SAPI fallback ------------------------------------------------------
    def _powershell(self) -> str:
        return shutil.which("powershell") or shutil.which("pwsh") or "powershell"

    def _detect_sapi_voice(self) -> str:
        if self.sapi_voice:
            return self.sapi_voice
        if "sapi" in self._voice_cache:
            return self._voice_cache["sapi"]  # type: ignore[return-value]
        name = ""
        try:
            ps = (
                "Add-Type -AssemblyName System.Speech;"
                "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices()"
                " | ForEach-Object { $_.VoiceInfo.Name }"
            )
            out = subprocess.run(
                [self._powershell(), "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=20, creationflags=CREATE_NO_WINDOW,
            )
            voices = [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()]
            prefs = ("ryan", "george", "united kingdom", "en-gb", "english (united kingdom)", "hazel")
            for pref in prefs:
                for v in voices:
                    if pref in v.lower():
                        name = v
                        break
                if name:
                    break
        except Exception:
            name = ""
        self._voice_cache["sapi"] = name
        return name

    def _sapi_synthesize(self, text: str, wav_path: Path) -> None:
        txt_path = wav_path.with_suffix(".txt")
        txt_path.write_text(text, encoding="utf-8")
        voice = self._detect_sapi_voice()

        def ps_quote(s: str) -> str:
            return "'" + s.replace("'", "''") + "'"

        select = ""
        if voice:
            select = (
                "try { $s.SelectVoice(" + ps_quote(voice) + ") } catch { }\n"
            )
        script = (
            "$ErrorActionPreference='Stop'\n"
            "Add-Type -AssemblyName System.Speech\n"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
            + select +
            "$s.Rate = 0\n$s.Volume = 100\n"
            "$s.SetOutputToWaveFile(" + ps_quote(str(wav_path)) + ")\n"
            "$t = Get-Content -Raw -Encoding UTF8 " + ps_quote(str(txt_path)) + "\n"
            "$s.Speak($t)\n$s.Dispose()\n"
        )
        proc = subprocess.run(
            [self._powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, timeout=90, creationflags=CREATE_NO_WINDOW,
        )
        try:
            txt_path.unlink()
        except OSError:
            pass
        if proc.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 100:
            raise RuntimeError(f"SAPI synthesis failed: {(proc.stderr or proc.stdout or '').strip()[:200]}")

    # -- playback -----------------------------------------------------------
    def _play_wav(self, wav_path: Path, on_amplitude: Optional[Callable[[float], None]],
                  stop_event: threading.Event) -> None:
        env, _dur = wav_envelope(wav_path)
        frame_s = 0.04

        def feeder() -> None:
            t0 = time.perf_counter()
            for i, lvl in enumerate(env):
                if stop_event.is_set():
                    break
                if on_amplitude:
                    try:
                        on_amplitude(lvl)
                    except Exception:
                        pass
                delay = t0 + (i + 1) * frame_s - time.perf_counter()
                if delay > 0:
                    stop_event.wait(delay)
            if on_amplitude:
                try:
                    on_amplitude(0.0)
                except Exception:
                    pass

        th = threading.Thread(target=feeder, name="jarvis-amp", daemon=True)
        th.start()
        try:
            import winsound
            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
        except Exception as exc:
            self._log(f"[Voice] playback error: {exc}")
        finally:
            stop_event.set()
            th.join(timeout=0.4)

    def speak(
        self,
        text: str,
        on_amplitude: Optional[Callable[[float], None]] = None,
        on_start: Optional[Callable[[Path], None]] = None,
        blocking: bool = True,
    ) -> bool:
        """Synthesise and play text. Returns True if audio was played."""
        spoken = sanitize_for_speech(text)
        if not spoken or self.engine == "none":
            if on_amplitude:
                try:
                    on_amplitude(0.0)
                except Exception:
                    pass
            return False
        result = {"ok": False}

        def run() -> None:
            with self._lock:
                wav_path = None
                try:
                    wav_path = self.synthesize_to_wav(spoken)
                    self._cleanup_old_wavs()
                    self._speaking = True
                    if on_start:
                        try:
                            on_start(wav_path)
                        except Exception:
                            pass
                    self._play_wav(wav_path, on_amplitude, self._stop_event)
                    result["ok"] = True
                except Exception as exc:
                    self._log(f"[Voice] synthesis error ({self.engine}): {exc}")
                    if on_amplitude:
                        try:
                            on_amplitude(0.0)
                        except Exception:
                            pass
                finally:
                    self._speaking = False

        if blocking:
            run()
            return bool(result["ok"])
        th = threading.Thread(target=run, name="jarvis-tts", daemon=True)
        th.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        try:
            if os.name == "nt":
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        time.sleep(0.05)
        self._stop_event.clear()

    @property
    def is_speaking(self) -> bool:
        return self._speaking


def make_voice(config: dict) -> JarvisVoice:
    return JarvisVoice(config)
