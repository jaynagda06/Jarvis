"""Build Jarvis.exe - a small double-click launcher for Jarvis (no console window).

Generates the golden-orbit icon from the UI renderer (`assets/jarvis.ico`) and
compiles `launcher/JarvisLauncher.cs` with the C# compiler that ships with
Windows (.NET Framework 4.x). No PyInstaller, no extra packages.

Run: py -3 tools/build_launcher.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "launcher" / "JarvisLauncher.cs"
ICON = ROOT / "assets" / "jarvis.ico"
EXE = ROOT / "Jarvis.exe"

CSC_CANDIDATES = (
    Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
)


def find_csc() -> Path:
    for path in CSC_CANDIDATES:
        if path.exists():
            return path
    raise SystemExit("csc.exe (.NET Framework 4.x) not found - it ships with Windows.")


def make_icon() -> None:
    """Render the idle JARVIS orb to a multi-size .ico for Jarvis.exe."""
    sys.path.insert(0, str(ROOT))
    from ui.orb_renderer import Anim, HoloRenderer  # noqa: E402

    ICON.parent.mkdir(parents=True, exist_ok=True)
    renderer = HoloRenderer()
    img = renderer._render_orb(256, 1.7, "idle", Anim(energy=0.5))
    sizes = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(ICON, format="ICO", sizes=sizes)
    print(f"Icon written: {ICON} ({ICON.stat().st_size} bytes)")


def build() -> None:
    if not SRC.exists():
        raise SystemExit(f"Launcher source missing: {SRC}")
    if not ICON.exists():
        make_icon()
    csc = find_csc()
    cmd = [
        str(csc),
        "/nologo",
        "/target:winexe",
        "/optimize+",
        f"/win32icon:{ICON}",
        f"/out:{EXE}",
        str(SRC),
    ]
    print("Compiling:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    if proc.returncode != 0 or not EXE.exists():
        raise SystemExit(f"Build failed (csc exit {proc.returncode})")
    print(f"Built: {EXE} ({EXE.stat().st_size} bytes)")


def main() -> int:
    if "--icon-only" in sys.argv:
        make_icon()
    elif "--rebuild-icon" in sys.argv:
        make_icon()
        build()
    else:
        build()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
