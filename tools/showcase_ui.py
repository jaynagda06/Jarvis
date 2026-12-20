"""Live showcase: run the real overlay, cycle states, screenshot the window."""

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402
from PIL import ImageGrab  # noqa: E402

from ui.holo_window import screen_metrics  # noqa: E402
from ui.pill_overlay import PillOverlay  # noqa: E402

OUT = ROOT / "logs" / "ui_preview"
OUT.mkdir(parents=True, exist_ok=True)

cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
cfg.setdefault("ui", {})["position"] = "top-center"

ui = PillOverlay(cfg)
ui.show()

SEQUENCE = [
    (0.0, "idle", "", "idle"),
    (1.6, "listening", "Yes? I heard 'jarvis'. Listening...", "listening"),
    (4.0, "thinking", "Cross-checking your request...", "thinking"),
    (6.4, "awaiting_answer", "Which folder should I organise — Downloads or Desktop?\nType or say your answer, then I'll build a plan.", "awaiting"),
    (9.2, "speaking", "Yes sir — organising your Downloads folder now.", "speaking"),
    (11.6, None, None, None),
]


def capture(name):
    sw, sh = screen_metrics()
    x, y = ui.window.x, ui.window.y
    bbox = (x, y, min(sw, x + ui.W), min(sh, y + ui.H))
    img = ImageGrab.grab(bbox=bbox)
    img.save(OUT / f"live_{name}.png")
    print(f"[shot] {name} at {time.perf_counter() - t0:.2f}s -> {img.size}")


t0 = time.perf_counter()


def run():
    for delay, state, text, shot in SEQUENCE:
        wait = delay - (time.perf_counter() - t0)
        if wait > 0:
            time.sleep(wait)
        if state is None:
            ui.destroy()
            return
        ui.set_state(state)
        if text is not None:
            ui.set_text(text)
        if shot:
            # grab mid-transition settle, ~0.8s later
            threading.Timer(0.85, capture, args=(shot,)).start()


threading.Thread(target=run, daemon=True).start()
ui.mainloop()
print("done")
