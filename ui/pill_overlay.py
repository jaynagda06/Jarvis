"""
pill_overlay.py — Jarvis holographic overlay (Fluent / Dynamic-Island style).

Public API is unchanged from the old Tkinter overlay:
    PillOverlay(config, on_state_change=...)
    .set_state("idle" | "listening" | "thinking" | "speaking" | "awaiting_answer")
    .set_text(text, subtext="")
    .set_amplitude(0..1)      # optional real audio level for the waveform
    .show() / .hide() / .destroy()
    .root.mainloop()          # kept for compatibility with main.py

Rendering is done by orb_renderer.HoloRenderer, presented through the
per-pixel-alpha Win32 layered window in holo_window.HoloWindow.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from queue import Empty, Queue
from typing import Callable, Optional

from ui.holo_window import HoloWindow, enable_dpi_awareness, screen_metrics, ui_scale
from ui.orb_renderer import Anim, HoloRenderer

# state -> minimum (panel width, panel height, orb energy) in logical px.
# Width and height grow from these minimums to fit the actual text.
STATE_TARGETS = {
    "idle": (252, 70, 0.30),
    "listening": (330, 108, 0.82),
    "thinking": (350, 110, 0.96),
    "speaking": (330, 108, 0.78),
    "awaiting_answer": (380, 132, 0.52),
}

MAX_TEXT_W = 330.0     # logical px — longest body line before wrapping
MAX_PANEL_W = 580.0    # logical px
MAX_PANEL_H = 268.0    # logical px

DEFAULT_IDLE_SUB = 'say "Hey Jarvis" or press Ctrl+Alt+J'

LOGICAL_WINDOW_W = 800
LOGICAL_WINDOW_H = 340


class Spring:
    """Damped spring — gives Fluent-style soft overshoot without jitter."""

    __slots__ = ("x", "v", "target", "k", "c")

    def __init__(self, value: float = 0.0, stiffness: float = 170.0, damping: float = 24.0):
        self.x = float(value)
        self.v = 0.0
        self.target = float(value)
        self.k = stiffness
        self.c = damping

    def step(self, dt: float) -> float:
        # sub-step so large frame gaps stay stable
        n = max(1, int(dt / 0.008))
        h = dt / n
        for _ in range(n):
            a = (self.target - self.x) * self.k - self.v * self.c
            self.v += a * h
            self.x += self.v * h
        return self.x


class PillOverlay:
    STATES = tuple(STATE_TARGETS.keys())

    def __init__(self, config: dict, on_state_change: Optional[Callable[[str], None]] = None):
        self.config = config or {}
        enable_dpi_awareness()
        ui_cfg = self.config.get("ui", {})
        self.ui_cfg = ui_cfg

        self.scale = float(ui_cfg.get("scale", 0)) or ui_scale()
        sw, sh = screen_metrics()
        self.W = int(min(LOGICAL_WINDOW_W * self.scale, max(320, sw - 20)))
        self.H = int(min(LOGICAL_WINDOW_H * self.scale, max(240, sh - 20)))

        self.fps = int(ui_cfg.get("fps", 60))
        self.renderer = HoloRenderer(self.config)
        self.on_state_change = on_state_change
        # Agent hooks (set by core/agent.py after construction)
        self.on_text_input: Optional[Callable[[str], None]] = None   # popup Enter
        self.on_input_cancel: Optional[Callable[[], None]] = None    # popup Esc
        self.on_activate: Optional[Callable[[], None]] = None        # hotkey / "Type a command…"
        self._popup = None
        self._popup_visible = False

        # --- logical state ------------------------------------------------
        self.state = "idle"
        self.body = ""
        self.sub = DEFAULT_IDLE_SUB
        self._queue: "Queue[tuple]" = Queue()
        self._amp = 0.0
        self._amp_time = 0.0
        self._t0 = time.perf_counter()

        # --- animated values (physical px) --------------------------------
        s = self.scale
        w0, h0, e0 = STATE_TARGETS["idle"]
        self.s_w = Spring(w0 * s, 190.0, 25.0)
        self.s_h = Spring(h0 * s, 190.0, 25.0)
        self.s_energy = Spring(e0, 90.0, 21.0)
        self.s_text = Spring(1.0, 260.0, 32.0)
        self.s_flash = Spring(0.0, 55.0, 14.0)

        n_bars = 34
        self.bars = [Spring(0.0, 480.0, 32.0) for _ in range(n_bars)]

        # --- window -------------------------------------------------------
        x, y = self._initial_position()
        self.window = HoloWindow(
            self.W, self.H, x, y, fps=self.fps,
            on_frame=self._on_frame,
            on_drag_end=self._on_drag_end,
            on_right_click=self._on_right_click,
            on_menu=self._on_menu,
            on_hotkey=self._on_hotkey,
        )
        self._shown = False

        # Global hotkey (default Ctrl+Alt+J): wake Jarvis anywhere in Windows
        self._register_configured_hotkey()

        # Compatibility: main.py does `self.ui.root.mainloop()`
        self.root = self

    # ------------------------------------------------------------------
    # Position persistence
    # ------------------------------------------------------------------
    def _state_file(self) -> Path:
        mem = self.config.get("memory", {})
        log_path = mem.get("task_log_path", "D:/Projects/Jarvis/logs/task_log.jsonl")
        return Path(log_path).parent / "ui_state.json"

    def _default_xy(self) -> tuple[int, int]:
        sw, sh = screen_metrics()
        ui_cfg = self.ui_cfg
        position = ui_cfg.get("position", "top-center")
        if position == "top-center":
            x = (sw - self.W) // 2
            y = int(ui_cfg.get("top_margin", 26) * self.scale)
        else:
            x = int(ui_cfg.get("pill_x", 100))
            y = int(ui_cfg.get("pill_y", 100))
        return self._clamp_xy(x, y)

    def _clamp_xy(self, x: int, y: int) -> tuple[int, int]:
        sw, sh = screen_metrics()
        x = max(0, min(int(x), max(0, sw - self.W)))
        y = max(0, min(int(y), max(0, sh - self.H)))
        return x, y

    def _initial_position(self) -> tuple[int, int]:
        try:
            data = json.loads(self._state_file().read_text(encoding="utf-8"))
            x, y = int(data["x"]), int(data["y"])
            sw, sh = screen_metrics()
            # only reuse if the whole overlay window is still on-screen
            if 0 <= x <= sw - self.W and 0 <= y <= sh - self.H:
                return self._clamp_xy(x, y)
        except Exception:
            pass
        return self._default_xy()

    def _on_drag_end(self, x: int, y: int) -> None:
        try:
            path = self._state_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"x": x, "y": y}), encoding="utf-8")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def set_state(self, state: str) -> None:
        self._queue.put(("state", state))

    def set_text(self, text: str, subtext: str = "") -> None:
        self._queue.put(("text", text, subtext))

    def set_amplitude(self, level: float) -> None:
        self._queue.put(("amp", float(level)))

    def ask_input(self, prompt: str = "", placeholder: str = "") -> None:
        """Show the dark text box just below the capsule with a prompt."""
        self._queue.put(("input_show", str(prompt or ""), str(placeholder or "")))

    def close_input(self) -> None:
        """Hide the text box (queued, applied on the UI thread)."""
        self._queue.put(("input_hide",))

    def show(self) -> None:
        self.window.show()
        self._shown = True

    def hide(self) -> None:
        self.window.hide()
        self._shown = False

    def destroy(self) -> None:
        try:
            self._hide_popup()
            if self._popup is not None:
                self._popup.destroy()
                self._popup = None
        except Exception:
            pass
        self.window.destroy()

    def mainloop(self) -> None:
        self.window.run()

    # ------------------------------------------------------------------
    # Queue handling (thread-safe entry point for the agent core)
    # ------------------------------------------------------------------
    def _drain(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except Empty:
                break
            kind = item[0]
            if kind == "state":
                self._apply_state(item[1])
            elif kind == "text":
                self._apply_text(item[1], item[2])
            elif kind == "amp":
                self._amp = max(0.0, min(1.0, item[1]))
                self._amp_time = time.perf_counter()
            elif kind == "input_show":
                self._show_popup(item[1], item[2])
            elif kind == "input_hide":
                self._hide_popup()
            elif kind == "input_submitted":
                if self.on_text_input:
                    try:
                        self.on_text_input(item[1])
                    except Exception as exc:
                        print(f"[UI] on_text_input error: {exc}")
            elif kind == "input_cancelled":
                if self.on_input_cancel:
                    try:
                        self.on_input_cancel()
                    except Exception as exc:
                        print(f"[UI] on_input_cancel error: {exc}")
            elif kind == "activate":
                if self.on_activate:
                    try:
                        self.on_activate()
                    except Exception as exc:
                        print(f"[UI] on_activate error: {exc}")

    # ------------------------------------------------------------------
    # Text input popup + global hotkey
    # ------------------------------------------------------------------
    def _register_configured_hotkey(self) -> None:
        spec = str(self.ui_cfg.get("hotkey", "Ctrl+Alt+J") or "").strip()
        if not spec:
            return
        try:
            mods = 0
            vk = 0
            for part in [p.strip().lower() for p in spec.split("+") if p.strip()]:
                if part in ("ctrl", "control"):
                    mods |= 0x0002
                elif part == "alt":
                    mods |= 0x0001
                elif part == "shift":
                    mods |= 0x0004
                elif part in ("win", "windows"):
                    mods |= 0x0008
                elif len(part) == 1:
                    vk = ord(part.upper())
                elif part.startswith("f") and part[1:].isdigit():
                    vk = 0x70 + int(part[1:]) - 1
            if mods and vk:
                ok = self.window.register_hotkey(9001, mods, vk)
                if ok:
                    print(f"[UI] Global hotkey registered: {spec}")
                else:
                    print(f"[UI] Could not register hotkey {spec} (maybe already in use) — use the right-click menu instead.")
        except Exception as exc:
            print(f"[UI] hotkey setup error: {exc}")

    def _on_hotkey(self, hotkey_id: int) -> None:
        if hotkey_id == 9001:
            self._queue.put(("activate",))

    def _show_popup(self, prompt: str, placeholder: str) -> None:
        try:
            if self._popup is None:
                from ui.text_input import TextInputPopup
                self._popup = TextInputPopup(on_submit=self._on_popup_submit, on_cancel=self._on_popup_cancel)
            if not self._popup.alive:
                return
            s = self.scale
            sw, sh = screen_metrics()
            target_w = self.s_w.target if self.s_w.target > 100 else STATE_TARGETS["awaiting_answer"][0] * s
            pw = int(max(360.0 * s, min(600.0 * s, max(target_w, 420.0 * s))))
            ph = int(78.0 * s)
            panel_h = max(self.s_h.x, STATE_TARGETS["awaiting_answer"][1] * s)
            x = int(self.window.x + (self.W - pw) / 2)
            y = int(self.window.y + panel_h + 10.0 * s)
            x = max(8, min(x, max(8, sw - pw - 8)))
            y = max(8, min(y, max(8, sh - ph - 8)))
            self._popup.show(prompt=prompt, placeholder=placeholder, x=x, y=y, width=pw, height=ph)
            self._popup_visible = True
        except Exception as exc:
            print(f"[UI] popup error: {exc}")

    def _hide_popup(self) -> None:
        self._popup_visible = False
        if self._popup is not None and self._popup.alive:
            try:
                self._popup.hide()
            except Exception:
                pass

    def _on_popup_submit(self, text: str) -> None:
        # Called on the popup thread — hand off to the UI thread queue
        self._popup_visible = False
        self._queue.put(("input_submitted", text))

    def _on_popup_cancel(self) -> None:
        self._popup_visible = False
        self._queue.put(("input_cancelled",))

    def _apply_state(self, state: str) -> None:
        if state not in STATE_TARGETS:
            state = "idle"
        changed = state != self.state
        self.state = state
        if state != "awaiting_answer" and self._popup_visible:
            # Jarvis moved on (thinking / working / speaking) — put the text box away
            self._hide_popup()
        self._retarget_layout(flash=changed)
        if changed and self.on_state_change:
            try:
                self.on_state_change(state)
            except Exception as exc:
                print(f"[UI] state_change callback error: {exc}")

    def _apply_text(self, text: str, subtext: str = "") -> None:
        body, sub = self._split_text(text, subtext)
        if body == self.body and sub == self.sub:
            return
        self.body, self.sub = body, sub
        # quick fade-in for freshly set text
        self.s_text.x = 0.0
        self.s_text.v = 0.0
        self.s_text.target = 1.0
        self._retarget_layout(flash=False)

    @staticmethod
    def _split_text(text: str, subtext: str) -> tuple[str, str]:
        lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
        if not lines:
            return "", subtext
        if len(lines) >= 2:
            last = lines[-1]
            low = last.lower()
            if (
                low.startswith("type or say")
                or low.startswith("confirm?")
                or low.startswith("say ")
                or low.startswith("(yes")
            ):
                return "\n".join(lines[:-1]), last
        return "\n".join(lines), subtext

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _text_width(self, pw: float, ph: float) -> float:
        s = self.scale
        orb_d = min(ph * 0.92, 168.0 * s)
        return max(40.0 * s, pw - (ph * 0.045 + orb_d + ph * 0.15) - ph * 0.16)

    def _retarget_layout(self, flash: bool = False) -> None:
        s = self.scale
        base_w, base_h, energy = STATE_TARGETS.get(self.state, STATE_TARGETS["idle"])
        pw = base_w * s
        ph = base_h * s
        body = self.body.strip()

        if body:
            m = self.renderer.text_metrics(s)
            has_wave = self.state in ("listening", "speaking")
            has_lower = bool(self.sub) or has_wave
            lower_h = m["sub_h"] if self.sub else (m["wave_h"] if has_wave else 0)
            gaps = m["gap1"] + (m["gap2"] if has_lower else 0)
            padding = 52.0 * s

            for _ in range(5):
                orb_d = min(ph * 0.92, 168.0 * s)
                margins = ph * 0.045 + ph * 0.15 + ph * 0.16
                natural = self.renderer.line_width(body, s)
                tw_goal = max(70.0 * s, min(MAX_TEXT_W * s, natural))
                new_w = min(MAX_PANEL_W * s, max(base_w * s, margins + orb_d + tw_goal))

                tw = self._text_width(new_w, ph)
                n = len(self.renderer.wrap_body(body, tw, s))
                need = m["title_h"] + gaps + n * m["line_h"] + lower_h + padding
                new_h = min(MAX_PANEL_H * s, max(base_h * s, need))

                converged = abs(new_w - pw) < 1.0 and abs(new_h - ph) < 1.0
                pw, ph = new_w, new_h
                if converged:
                    break

        self.s_w.target = pw
        self.s_h.target = ph
        self.s_energy.target = energy
        if flash:
            self.s_flash.x = 1.0
            self.s_flash.v = 0.0
            self.s_flash.target = 0.0

    # ------------------------------------------------------------------
    # Frame
    # ------------------------------------------------------------------
    def _on_frame(self, dt: float) -> None:
        self._drain()
        t = time.perf_counter() - self._t0
        dt = min(max(dt, 0.001), 0.05)

        # amplitude (real input if recently provided, else a lively simulation)
        now = time.perf_counter()
        if now - self._amp_time < 0.5:
            amp = self._amp
        else:
            amp = 0.55 + 0.28 * math.sin(t * 2.3) + 0.17 * math.sin(t * 7.1)
        amp = max(0.0, min(1.0, amp))

        if self.state == "listening":
            self.s_energy.target = STATE_TARGETS["listening"][2] + 0.12 * amp
        elif self.state == "speaking":
            self.s_energy.target = STATE_TARGETS["speaking"][2] + 0.18 * amp

        # animate springs
        self.s_w.step(dt)
        self.s_h.step(dt)
        self.s_energy.step(dt)
        self.s_text.step(dt)
        self.s_flash.step(dt)

        levels = [b.x for b in self.bars]
        if self.state in ("listening", "speaking"):
            self._update_wave(t, amp, dt)
            levels = [max(0.0, min(1.0, b.x)) for b in self.bars]

        caret = (t % 1.1) < 0.55
        anim = Anim(
            panel_w=self.s_w.x,
            panel_h=self.s_h.x,
            energy=max(0.0, min(1.0, self.s_energy.x)),
            text_alpha=max(0.0, min(1.0, self.s_text.x)),
            flash=max(0.0, min(1.0, self.s_flash.x)),
            levels=levels,
            caret=caret,
            scale=self.scale,
        )

        if not self._shown:
            return
        frame = self.renderer.render(self.W, self.H, t, self.state, self.body, self.sub, anim)
        self.window.present(frame)

    def _update_wave(self, t: float, amp: float, dt: float) -> None:
        n = len(self.bars)
        speaking = self.state == "speaking"
        for i, bar in enumerate(self.bars):
            ph = i * 0.62
            if speaking:
                env = 0.48 + 0.52 * amp
                wob = 0.58 * abs(math.sin(t * 4.6 + ph)) + 0.42 * abs(math.sin(t * 8.3 + ph * 0.37))
            else:
                env = 0.42 + 0.58 * amp
                wob = 0.60 * abs(math.sin(t * 6.2 + ph)) + 0.40 * abs(math.sin(t * 11.0 + ph * 0.53))
            tgt = env * (0.16 + 0.84 * wob)
            bar.target = max(0.08, min(1.0, tgt))
            bar.step(dt)

    # ------------------------------------------------------------------
    # Context menu
    # ------------------------------------------------------------------
    def _on_right_click(self, screen_x: int, screen_y: int) -> None:
        try:
            self.window.show_menu(screen_x, screen_y, [
                (103, "Type a command…   (Ctrl+Alt+J)"),
                (101, "Reset position"),
                (102, "Hide text"),
                (190, "Quit Jarvis"),
            ])
        except Exception as exc:
            print(f"[UI] menu error: {exc}")

    def _on_menu(self, cmd: int) -> None:
        if cmd == 103:
            self._queue.put(("activate",))
        elif cmd == 101:
            x, y = self._default_xy()
            self.window.move_to(x, y)
            self._on_drag_end(x, y)
        elif cmd == 102:
            self.body = ""
            self.sub = ""
            self.s_text.x = 0.0
            self.s_text.target = 0.0
        elif cmd == 190:
            self.destroy()
