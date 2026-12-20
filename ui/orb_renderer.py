"""
orb_renderer.py — Pillow renderer for the Jarvis holographic overlay.

Draws a golden wireframe energy sphere (JARVIS-style hologram) inside a
Fluent/acrylic capsule, with additive bloom, orbiting dashed rings, surface
sparks, a live waveform and text.

Everything is rendered into an RGBA image with true alpha, then handed to
HoloWindow for per-pixel compositing over the desktop.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

# ----------------------------------------------------------------------------
# Palette
# ----------------------------------------------------------------------------
GOLD = (255, 196, 82)
GOLD_HOT = (255, 242, 210)
AMBER = (255, 152, 48)
EMBER = (150, 62, 10)

TEXT = (244, 238, 226)
TEXT_SUB = (163, 152, 133)
TEXT_TITLE = (255, 208, 126)

PANEL_TOP = (14, 16, 25)
PANEL_BOT = (5, 6, 10)

TITLE_PX = 11.0
STATE_PX = 9.0
BODY_PX = 13.5
SUB_PX = 10.5

FONT_DIR = "C:/Windows/Fonts/"
FONT_FILES = {
    "light": ["segoeuil.ttf", "segoeui.ttf"],
    "regular": ["segoeui.ttf", "segoeuil.ttf"],
    "semibold": ["seguisb.ttf", "segoeuib.ttf", "segoeui.ttf"],
    "bold": ["segoeuib.ttf", "seguisb.ttf", "segoeui.ttf"],
}


def _lerp(a, b, t: float):
    t = max(0.0, min(1.0, t))
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def _clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def _radial_mask(radius: float, power: float = 1.0) -> Image.Image:
    """Circular falloff: 255 at centre, 0 exactly at `radius`."""
    d = max(2, int(radius * 2))
    g = Image.radial_gradient("L").resize((d, d), Image.BILINEAR)
    g = g.point(lambda v: max(0, 255 - int(v * 1.4142)))
    if power != 1.0:
        g = g.point(lambda v: int((v / 255.0) ** power * 255))
    return g


_HOT_LUT = [
    (_lerp(GOLD, GOLD_HOT, (i / 255.0 - 0.72) / 0.28) if i / 255.0 > 0.72
     else _lerp(EMBER, GOLD, (i / 255.0) / 0.72))
    for i in range(256)
]


@dataclass
class Anim:
    """Animated values handed from the overlay to the renderer each frame."""

    panel_w: float = 250.0
    panel_h: float = 68.0
    energy: float = 0.3
    text_alpha: float = 1.0
    flash: float = 0.0
    levels: list = field(default_factory=list)
    caret: bool = False
    scale: float = 1.0


class HoloRenderer:
    def __init__(self, config: Optional[dict] = None):
        self.config = config or {}
        self._fonts: dict = {}
        self._sparks = []
        self._debris = []
        self._filaments = []
        self._mask_cache: dict = {}
        self._strip_cache: dict = {}
        self._panel_cache: dict = {}
        self._mask_img_cache: dict = {}
        rng = random.Random(20240517)

        # Surface sparks: lat/lon on the sphere + depth, size, twinkle phase
        for _ in range(240):
            lat = math.asin(rng.uniform(-1, 1))
            lon = rng.uniform(0, math.tau)
            self._sparks.append(
                (lat, lon, rng.uniform(0.30, 1.0), rng.uniform(0.5, 1.8), rng.uniform(0, math.tau))
            )

        # Free-floating debris orbiting outside the shell
        for _ in range(55):
            ang = rng.uniform(0, math.tau)
            rad = rng.uniform(1.02, 1.22)
            self._debris.append((ang, rad, rng.uniform(0.15, 0.6), rng.uniform(0, math.tau)))

        # Short chaotic energy filaments inside the shell
        for _ in range(80):
            ang = rng.uniform(0, math.tau)
            rad0 = rng.uniform(0.10, 0.92)
            length = rng.uniform(0.04, 0.20)
            self._filaments.append((ang, rad0, length, rng.uniform(0.20, 0.85)))

    # ------------------------------------------------------------------
    # Fonts
    # ------------------------------------------------------------------
    def _font(self, size: int, weight: str = "regular") -> ImageFont.FreeTypeFont:
        key = (weight, size)
        if key in self._fonts:
            return self._fonts[key]
        font = None
        for name in FONT_FILES.get(weight, FONT_FILES["regular"]):
            try:
                font = ImageFont.truetype(FONT_DIR + name, size)
                break
            except OSError:
                continue
        if font is None:
            font = ImageFont.load_default(size=size)
        self._fonts[key] = font
        return font

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    def render(
        self,
        width: int,
        height: int,
        t: float,
        state: str,
        body: str,
        sub: str,
        anim: Anim,
    ) -> Image.Image:
        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))

        pw = max(40, anim.panel_w)
        ph = max(30, anim.panel_h)
        px = (width - pw) / 2.0
        py = (height - ph) / 2.0

        self._draw_panel(canvas, px, py, pw, ph, t, anim)
        self._draw_orb(canvas, px, py, pw, ph, t, state, anim)
        self._draw_text(canvas, px, py, pw, ph, t, state, body, sub, anim)
        return canvas

    # ------------------------------------------------------------------
    # Panel (Fluent acrylic capsule)
    # ------------------------------------------------------------------
    def _draw_panel(self, canvas, x, y, w, h, t, anim):
        s = anim.scale
        # quantise to 4px so morphing frames reuse cached capsules
        wq = max(8, int(round(w / 4.0)) * 4)
        hq = max(8, int(round(h / 4.0)) * 4)
        pad = int(40 * s)
        key = (wq, hq, round(s, 2))
        cached = self._panel_cache.get(key)
        if cached is None:
            cached = self._build_panel(wq, hq, pad, s)
            if len(self._panel_cache) >= 14:
                self._panel_cache.pop(next(iter(self._panel_cache)))
            self._panel_cache[key] = cached
        xq = int(round(x + (w - wq) / 2.0))
        yq = int(round(y + (h - hq) / 2.0))
        canvas.alpha_composite(cached, (xq - pad, yq - pad))

    def _rounded_mask(self, w: int, h: int, radius: float) -> Image.Image:
        """Anti-aliased capsule mask (drawn 2x then downscaled)."""
        key = (w, h, round(radius, 1))
        mask = self._mask_img_cache.get(key)
        if mask is None:
            big = Image.new("L", (w * 2, h * 2), 0)
            ImageDraw.Draw(big).rounded_rectangle(
                (0, 0, w * 2 - 1, h * 2 - 1), radius=radius * 2, fill=255
            )
            if len(self._mask_img_cache) > 28:
                self._mask_img_cache.clear()
            mask = big.resize((w, h), Image.LANCZOS)
            self._mask_img_cache[key] = mask
        return mask

    def _build_panel(self, w: int, h: int, pad: int, s: float) -> Image.Image:
        """Compose the whole glass capsule (glow + body + sheen + border)."""
        radius = h / 2.0
        blur_r = max(6, int(15 * s))

        glow = Image.new("L", (w + pad * 2, h + pad * 2), 0)
        ImageDraw.Draw(glow).rounded_rectangle(
            (pad, pad, pad + w, pad + h), radius=radius, fill=255
        )
        glow = glow.filter(ImageFilter.GaussianBlur(blur_r))
        out = Image.new("RGBA", glow.size, GOLD + (0,))
        out.putalpha(glow.point(lambda v: int(v * 0.16)))

        # Acrylic body: vertical gradient (strip cached per height)
        strip = self._strip_cache.get(h)
        if strip is None:
            strip = Image.new("RGB", (1, h))
            for i in range(h):
                strip.putpixel((0, i), _lerp(PANEL_TOP, PANEL_BOT, (i / max(1, h - 1)) ** 0.85))
            self._strip_cache[h] = strip
        body = strip.resize((w, h), Image.BILINEAR).convert("RGBA")
        mask = self._rounded_mask(w, h, radius)

        # Warm light spill from the orb, localised to the left end
        spill_r = int(h * 0.95)
        spill = Image.new("L", (w, h), 0)
        spill.paste(self._radial(spill_r, 2.2), (h // 2 - spill_r, h // 2 - spill_r))
        spill = ImageChops.multiply(spill.point(lambda v: int(v * 0.22)), mask)
        spill_img = Image.new("RGBA", (w, h), (255, 168, 74, 0))
        spill_img.putalpha(spill)
        body = Image.alpha_composite(body, spill_img)

        # Glass sheen along the top edge
        sheen = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(sheen).rounded_rectangle(
            (int(2 * s), int(1.5 * s), w - int(2 * s), int(h * 0.45)),
            radius=int(h * 0.35), fill=(255, 255, 255, 5),
        )
        body = Image.alpha_composite(body, sheen)
        body.putalpha(mask)
        out.alpha_composite(body, (pad, pad))

        # Gold rim + inner highlight
        lines = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ld = ImageDraw.Draw(lines)
        ld.rounded_rectangle(
            (0, 0, w - 1, h - 1), radius=radius,
            outline=GOLD + (72,), width=max(1, int(s)),
        )
        ld.rounded_rectangle(
            (max(1, int(s)), max(1, int(s)), w - 1 - max(1, int(s)), h - 1 - max(1, int(s))),
            radius=radius - s, outline=(255, 240, 214, 12), width=1,
        )
        out.alpha_composite(lines, (pad, pad))
        return out

    # ------------------------------------------------------------------
    # Holographic sphere
    # ------------------------------------------------------------------
    def _draw_orb(self, canvas, px, py, pw, ph, t, state, anim):
        s = anim.scale
        d = max(16.0, min(ph * 0.92, 168.0 * s))
        orb = self._render_orb(int(d), t, state, anim)
        ox = int(px + ph * 0.045)
        oy = int(py + (ph - d) / 2.0)
        canvas.alpha_composite(orb, (ox, oy))

    def _render_orb(self, display_d: int, t: float, state: str, anim: Anim) -> Image.Image:
        energy = _clamp(anim.energy)
        flash = _clamp(anim.flash)

        ss = 1.5
        # supersample 1.5x then downsample: smooth lines without the 2x cost
        S = max(28, min(int(display_d * ss), 216))
        pad = int(S * 0.24)
        total = S + pad * 2
        c = total / 2.0
        R = S / 2.0

        spin_speed = {
            "idle": 0.22, "listening": 0.75, "thinking": 1.7, "speaking": 0.55,
        }.get(state, 0.35)
        spin = t * spin_speed
        breath = 0.5 + 0.5 * math.sin(t * 1.4)

        img = Image.new("RGB", (total, total), (0, 0, 0))

        # --- outer halo -------------------------------------------------
        self._add_glow(
            img, c, c, R * 1.85, (255, 150, 44),
            intensity=(0.30 + energy * 0.45) * (0.88 + 0.12 * breath), power=2.6,
        )

        # --- soft inner atmosphere --------------------------------------
        self._add_glow(
            img, c, c, R * 0.95, (255, 176, 92),
            intensity=0.16 + energy * 0.22, power=1.9,
        )

        spin_deg = math.degrees(spin)

        # --- wireframe shell (all polyline dashes, rotation baked in) ----
        wire = Image.new("RGB", (total, total), (0, 0, 0))
        wd = ImageDraw.Draw(wire)
        lw = max(1, int(R / 85))

        # latitudes (horizontal bands, perspective-flattened)
        for i in range(-6, 7):
            lat = i * (math.pi / 14.0)
            yy = c + R * math.sin(lat) * 0.97
            rx = R * math.cos(lat)
            ry = max(1.0, rx * 0.155)
            shade = 0.72 + 0.28 * math.sin(spin * 0.8 + i * 1.3)
            bright = (0.30 + 0.46 * abs(math.cos(lat))) * shade * (0.55 + energy * 0.55)
            self._ellipse(
                wd, c, yy, rx, ry, self._hot_color(bright),
                dash=12.0, gap=10.0, offset=spin_deg * 0.9 + i * 19, width=lw,
            )

        # meridians (vertical bands) tilted for 3D
        for k in range(16):
            phi = k * (math.pi / 16.0) + spin
            rx = abs(math.cos(phi)) * R
            if rx < 1.2:
                continue
            front = abs(math.sin(phi))
            bright = (0.14 + 0.62 * front) * (0.55 + energy * 0.55)
            self._ellipse(
                wd, c, c, rx, R, self._hot_color(bright), rot=13.0,
                dash=13.0, gap=11.0, offset=spin_deg * 1.2 + k * 23, width=lw,
            )

        # inner filaments — chaotic energy
        for ang, rad0, length, b in self._filaments:
            a = ang + spin * 0.45
            rr = R * 0.96
            x0 = c + math.cos(a) * rr * rad0
            y0 = c + math.sin(a) * rr * rad0
            x1 = c + math.cos(a + 0.45) * rr * (rad0 + length)
            y1 = c + math.sin(a + 0.45) * rr * (rad0 + length)
            wd.line((x0, y0, x1, y1), fill=self._hot_color(b * (0.30 + energy * 0.65)), width=1)

        # accretion disc (bright core swirl)
        self._ellipse(
            wd, c, c, R * 0.46, R * 0.15, self._hot_color(0.95), rot=-18.0,
            dash=26.0, gap=14.0, offset=-spin_deg * 3.8, width=max(1, lw + 1),
        )
        self._ellipse(
            wd, c, c, R * 0.60, R * 0.195, self._hot_color(0.45), rot=-18.0,
            dash=8.0, gap=18.0, offset=spin_deg * 2.6, width=lw,
        )

        # core swirl: arcs orbiting the hot centre
        for k in range(6):
            rr = R * (0.11 + 0.045 * k)
            ry = rr * (0.42 + 0.06 * (k % 3))
            b = (0.85 - 0.09 * k) * (0.55 + energy * 0.45)
            self._ellipse(
                wd, c, c, rr * 1.5, ry, self._hot_color(b), rot=-18.0,
                dash=42.0 + k * 6, gap=38.0,
                offset=spin_deg * (4.5 + 1.2 * k) + k * 47, width=lw,
            )

        # orbital rings (dashed, rotating, different tilts)
        self._ellipse(
            wd, c, c, R * 1.14, R * 0.42, self._hot_color((0.45 + energy * 0.55)),
            rot=-24.0, dash=5.0, gap=9.0, offset=spin_deg * 1.6, width=lw,
        )
        self._ellipse(
            wd, c, c, R * 1.24, R * 0.32, self._hot_color(0.7 * (0.45 + energy * 0.55)),
            rot=26.0, dash=3.0, gap=12.0, offset=spin_deg * 2.8 + 1.7 * 57.3, width=lw,
        )

        img = ImageChops.add(img, wire)

        # --- surface sparks ---------------------------------------------
        sparks = Image.new("RGB", (total, total), (0, 0, 0))
        sd = ImageDraw.Draw(sparks)
        for lat, lon, depth_bias, sz, ph in self._sparks:
            lon_t = lon + spin * 1.15
            x = c + R * math.cos(lat) * math.cos(lon_t)
            y = c + R * math.sin(lat)
            depth = math.cos(lat) * math.sin(lon_t)
            twinkle = 0.55 + 0.45 * math.sin(t * 3.4 + ph)
            b = _clamp((0.20 + 0.80 * max(0.0, depth)) * twinkle * depth_bias * (0.5 + energy * 0.7))
            if b <= 0.05:
                continue
            r = max(0.8, sz * R / 150.0 * (0.5 + depth * 0.6))
            sd.ellipse((x - r, y - r, x + r, y + r), fill=self._hot_color(min(1.0, b * 1.2)))
            if b > 0.62 and r > 1.1:
                sd.line(
                    (x, y, x - math.cos(lon_t) * r * 5, y - math.sin(lon_t) * r * 1.8),
                    fill=self._hot_color(b * 0.30), width=1,
                )

        # --- orbiting debris outside the shell --------------------------
        for ang, rad, b, ph in self._debris:
            a = ang + spin * 0.6
            x = c + math.cos(a) * R * rad
            y = c + math.sin(a) * R * rad * 0.55
            tw = 0.5 + 0.5 * math.sin(t * 2.2 + ph)
            sd.ellipse(
                (x, y, x + max(1.0, R / 120), y + max(1.0, R / 120)),
                fill=self._hot_color(b * tw * 0.7),
            )

        img = ImageChops.add(img, sparks)

        # --- core: hot centre -------------------------------------------
        self._add_glow(
            img, c, c, R * 0.26, (255, 234, 184),
            intensity=0.46 + energy * 0.36 + flash * 0.4, power=1.7,
        )

        # --- bloom (computed at half resolution: identical look, 4x cheaper)
        lum = img.convert("L")
        half = max(16, total // 2)
        bright = lum.resize((half, half), Image.BILINEAR).point(
            lambda v: 0 if v < 60 else min(255, int((v - 60) * 3.0))
        )
        blur = bright.filter(ImageFilter.GaussianBlur(max(1.0, R * 0.10)))
        bloom = ImageOps.colorize(blur, black=(0, 0, 0), white=(255, 162, 56)).resize(
            (total, total), Image.BILINEAR
        )
        img = ImageChops.add(img, bloom)

        # global flicker / flash
        flicker = 1.0 + 0.030 * math.sin(t * 9.0) + flash * 0.5
        img = Image.eval(img, lambda v: min(255, int(v * flicker)))

        # --- to RGBA (alpha from luminance) -----------------------------
        alpha = img.convert("L").point(lambda v: min(255, int((v / 255.0) ** 0.88 * 420)))
        out = img.convert("RGBA")
        out.putalpha(alpha)

        # subtle dark core so the sphere occludes the panel behind it
        shell = Image.new("RGBA", (total, total), (0, 0, 0, 0))
        ImageDraw.Draw(shell).ellipse(
            (c - R * 0.96, c - R * 0.96, c + R * 0.96, c + R * 0.96),
            fill=(9, 6, 3, int(120 * (0.45 + energy * 0.55))),
        )
        shell.alpha_composite(out)

        return shell.resize((display_d, display_d), Image.LANCZOS)

    def _add_glow(self, img, cx, cy, radius, color, intensity=1.0, power=2.0):
        # keep the glow inside the canvas (avoids oversized padded crops)
        r = max(2, min(int(radius), int(cx), int(cy), img.width - int(cx) - 1, img.height - int(cy) - 1))
        mask = self._radial(r, power)
        mask = mask.point(lambda v: int(v * intensity))
        d = r * 2
        layer = Image.new("RGB", (d, d), color)
        x0 = int(cx - r)
        y0 = int(cy - r)
        box = (x0, y0, x0 + d, y0 + d)
        region = img.crop(box)
        if region.size != (d, d):
            return
        glow = Image.new("RGB", (d, d), (0, 0, 0))
        glow.paste(layer, (0, 0), mask)
        img.paste(ImageChops.add(region, glow), box[:2])

    @staticmethod
    def _hot_color(b: float):
        return _HOT_LUT[int(_clamp(b) * 255)]

    def _radial(self, radius: float, power: float = 1.0) -> Image.Image:
        """Cached circular falloff mask (255 centre -> 0 edge)."""
        r = max(2, int(radius))
        key = (r, round(power, 2))
        mask = self._mask_cache.get(key)
        if mask is None:
            if len(self._mask_cache) > 160:
                self._mask_cache.clear()
            mask = _radial_mask(radius, power)
            self._mask_cache[key] = mask
        return mask

    @staticmethod
    def _ellipse(draw, cx, cy, rx, ry, color, rot=0.0, dash=10.0, gap=8.0,
                 offset=0.0, width=1, solid=False):
        """Ellipse (or dashed ring) drawn as polylines with rotation baked in.

        PIL's draw.arc is ~15x slower than draw.line; computing the points here
        lets the hologram rings spin at 60 fps without per-frame image rotation.
        """
        cr = math.cos(math.radians(rot))
        sr = math.sin(math.radians(rot))
        if solid:
            pts = []
            for j in range(49):
                th = (j / 48.0) * math.tau
                ex = rx * math.cos(th)
                ey = ry * math.sin(th)
                pts.append((cx + ex * cr - ey * sr, cy + ex * sr + ey * cr))
            draw.line(pts, fill=color, width=width, joint="curve")
            return

        total = dash + gap
        npts = 3 if dash <= 14.0 else (5 if dash <= 32.0 else 7)
        a = (offset % total) - total
        while a < 360.0:
            pts = []
            inv = dash / npts
            for j in range(npts + 1):
                th = math.radians(a + inv * j)
                ex = rx * math.cos(th)
                ey = ry * math.sin(th)
                pts.append((cx + ex * cr - ey * sr, cy + ex * sr + ey * cr))
            draw.line(pts, fill=color, width=width, joint="curve")
            a += total

    # ------------------------------------------------------------------
    # Text
    # ------------------------------------------------------------------
    def _draw_text(self, canvas, px, py, pw, ph, t, state, body, sub, anim):
        s = anim.scale
        alpha = _clamp(anim.text_alpha)
        if alpha <= 0.01:
            return

        # draw on a layer cropped to the capsule (much cheaper to composite
        # than a full-window transparent layer)
        ox, oy = int(px), int(py)
        layer = Image.new("RGBA", (max(1, int(pw) + 2), max(1, int(ph) + 2)), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)

        f_title = self._font(max(8, int(TITLE_PX * s)), "semibold")
        f_state = self._font(max(8, int(STATE_PX * s)), "regular")
        f_body = self._font(max(9, int(BODY_PX * s)), "regular")
        f_sub = self._font(max(8, int(SUB_PX * s)), "regular")

        d_orb = min(ph * 0.92, 168.0 * s)
        tx = px + ph * 0.045 + d_orb + ph * 0.15
        tw = max(20, px + pw - tx - ph * 0.16)
        txc = int(tx) - ox

        # --- measure stack ---------------------------------------------
        title = "JARVIS"
        state_label = {
            "idle": "offline",
            "listening": "listening",
            "thinking": "processing",
            "speaking": "speaking",
            "awaiting_answer": "awaiting you",
        }.get(state, "offline")

        body_lines = self.wrap_body(body, tw, s, f_body) if body else []
        line_h = int(f_body.size * 1.34) if body_lines else 0
        show_wave = state in ("listening", "speaking")
        sub_line = sub if (sub and not show_wave) else ""
        wave_h = int(15 * s) if show_wave else 0

        title_h = int(f_title.size * 1.30)
        sub_h = int(f_sub.size * 1.45) if (sub_line or show_wave) else 0
        gap1 = int(3 * s) if body_lines else 0
        gap2 = int(5 * s) if (sub_line or show_wave) else 0

        total_h = title_h + gap1 + len(body_lines) * line_h + gap2 + max(sub_h, wave_h)
        cy = py + (ph - total_h) / 2.0

        # --- title row ---------------------------------------------------
        ty = int(cy) - oy
        x = txc
        for ch in title:
            d.text((x, ty), ch, font=f_title, fill=TEXT_TITLE + (int(255 * alpha),))
            x += d.textlength(ch, font=f_title) + 1.9 * s
        sx = x + int(6 * s)
        d.text(
            (sx, ty + int(1.5 * s)), state_label, font=f_state,
            fill=(148, 138, 122, int(200 * alpha)),
        )

        # --- body --------------------------------------------------------
        y = ty + title_h + gap1
        for line in body_lines:
            d.text((txc, y), line, font=f_body, fill=TEXT + (int(250 * alpha),))
            y += line_h

        # --- sub / waveform ---------------------------------------------
        sy = y + gap2
        if show_wave:
            self._draw_wave(d, txc, sy, tw, wave_h, s, anim, alpha)
        elif sub_line:
            d.text((txc, sy), sub_line, font=f_sub, fill=TEXT_SUB + (int(230 * alpha),))
            if state == "awaiting_answer" and anim.caret:
                caret_x = txc + d.textlength(sub_line, font=f_sub) + int(4 * s)
                d.rounded_rectangle(
                    (caret_x, sy + int(1.5 * s), caret_x + max(1, int(1.7 * s)),
                     sy + int(f_sub.size * 1.0)),
                    radius=1, fill=GOLD + (int(245 * alpha),),
                )

        canvas.alpha_composite(layer, (ox, oy))

    def _draw_wave(self, d, x, y, w, h, s, anim, alpha):
        levels = anim.levels or []
        n = min(len(levels), 34)
        if n == 0:
            return
        bar_w = max(1.5, 2.4 * s)
        gap = max(1.5, 2.6 * s)
        max_bars = int(w // (bar_w + gap))
        n = min(n, max_bars)
        if n <= 0:
            return
        for i in range(n):
            lvl = _clamp(levels[i])
            bh = max(1.6 * s, lvl * h)
            bx = x + i * (bar_w + gap)
            by = y + (h - bh) / 2.0
            col = _lerp(GOLD, GOLD_HOT, lvl)
            d.rounded_rectangle(
                (bx, by, bx + bar_w, by + bh), radius=bar_w / 2.0,
                fill=col + (int(235 * alpha),),
            )

    def line_width(self, text: str, scale: float) -> float:
        """Width in px of the widest explicit line (no wrapping)."""
        font = self.body_font(scale)
        probe = ImageDraw.Draw(Image.new("L", (4, 4)))
        return max((probe.textlength(p, font=font) for p in str(text).splitlines()), default=0.0)

    def body_font(self, scale: float):
        return self._font(max(9, int(BODY_PX * scale)), "regular")

    def wrap_body(self, text: str, width: float, scale: float, font=None, max_lines: int = 6) -> list[str]:
        """Wrap text to a pixel width, preserving explicit newlines."""
        font = font or self.body_font(scale)
        probe = ImageDraw.Draw(Image.new("L", (4, 4)))
        lines: list[str] = []
        for para in str(text).splitlines():
            words = para.split()
            if not words:
                continue
            cur = ""
            for word in words:
                trial = f"{cur} {word}".strip()
                if probe.textlength(trial, font=font) <= width or not cur:
                    cur = trial
                else:
                    lines.append(cur)
                    cur = word
            if cur:
                lines.append(cur)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while probe.textlength(last + "…", font=font) > width and len(last) > 1:
                last = last[:-1]
            lines[-1] = last + "…"
        return lines

    def text_metrics(self, scale: float) -> dict:
        """Pixel metrics used for layout/height calculation."""
        return {
            "title_h": int(max(8, int(TITLE_PX * scale)) * 1.30),
            "line_h": int(self.body_font(scale).size * 1.34),
            "sub_h": int(max(8, int(SUB_PX * scale)) * 1.45),
            "gap1": int(3 * scale),
            "gap2": int(5 * scale),
            "wave_h": int(15 * scale),
        }
