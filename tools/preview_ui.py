"""Dev tool: render each UI state to PNG so the design can be reviewed offline."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw  # noqa: E402

from ui.orb_renderer import Anim, HoloRenderer  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "logs" / "ui_preview"
OUT.mkdir(parents=True, exist_ok=True)

W, H = 760, 320

STATES = {
    "idle": dict(
        panel_w=252, panel_h=70, energy=0.32,
        body="", sub='say "Jarvis" to wake me', state="idle",
    ),
    "listening": dict(
        panel_w=440, panel_h=116, energy=0.85,
        body="", sub="", state="listening",
    ),
    "thinking": dict(
        panel_w=470, panel_h=120, energy=1.0,
        body="Cross-checking your request…", sub="building a plan", state="thinking",
    ),
    "speaking": dict(
        panel_w=460, panel_h=120, energy=0.9,
        body="Yes sir — organising your Downloads folder now.", sub="", state="speaking",
    ),
    "awaiting_answer": dict(
        panel_w=540, panel_h=172, energy=0.5,
        body="Which folder should I organise — Downloads or Desktop?",
        sub="type or say your answer", state="awaiting_answer",
    ),
}


def backdrop(w, h):
    img = Image.new("RGB", (w, h), (18, 20, 26))
    d = ImageDraw.Draw(img)
    for i in range(h):
        d.line((0, i, w, i), fill=(18 + i // 8, 20 + i // 9, 27 + i // 7))
    # fake desktop elements for contrast
    d.rounded_rectangle((40, 60, 300, 260), radius=14, fill=(38, 41, 50))
    d.rounded_rectangle((430, 40, 720, 280), radius=14, fill=(60, 52, 40))
    return img


def main():
    renderer = HoloRenderer()
    levels = [abs((i * 37) % 23 - 11) / 11.0 for i in range(34)]

    for name, cfg in STATES.items():
        state = cfg.pop("state")
        anim = Anim(
            panel_w=cfg["panel_w"], panel_h=cfg["panel_h"],
            energy=cfg["energy"], text_alpha=1.0,
            levels=levels, caret=True, scale=1.0,
        )
        frame = renderer.render(W, H, 1.7, state, cfg["body"], cfg["sub"], anim)

        # on checker/dark backdrop
        bg = backdrop(W, H).convert("RGBA")
        bg.alpha_composite(frame)
        bg.save(OUT / f"{name}.png")

        # on pure black (to inspect glow falloff)
        black = Image.new("RGBA", (W, H), (0, 0, 0, 255))
        black.alpha_composite(frame)
        black.save(OUT / f"{name}_black.png")

    # animation strip for the orb alone
    strip = Image.new("RGBA", (5 * 320, 320), (12, 13, 18, 255))
    for i in range(5):
        a = Anim(panel_w=320, panel_h=200, energy=1.0, scale=1.0, levels=levels)
        f = renderer.render(320, 320, i * 0.35, "thinking", "", "", a)
        strip.alpha_composite(f, (i * 320, 0))
    strip.save(OUT / "orb_spin.png")

    print(f"wrote previews to {OUT}")


if __name__ == "__main__":
    start = time.perf_counter()
    main()
    print(f"elapsed {time.perf_counter() - start:.2f}s")
