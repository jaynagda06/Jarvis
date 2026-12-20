"""
skills/system_info/steps.py — quick, offline system status report.
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import _sdk


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _gb(n: float) -> float:
    return round(float(n) / (1024 ** 3), 1)


def memory_info() -> dict:
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return {
                "total_gb": _gb(st.ullTotalPhys),
                "free_gb": _gb(st.ullAvailPhys),
                "used_percent": int(st.dwMemoryLoad),
            }
    except Exception:
        pass
    return {}


def disk_info() -> list[dict]:
    out = []
    if os.name == "nt":
        drives = [f"{c}:\\" for c in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")]
    else:
        drives = ["/"]
    for d in drives:
        try:
            u = shutil.disk_usage(d)
            out.append({"drive": d, "total_gb": _gb(u.total), "free_gb": _gb(u.free), "used_percent": int(100 * u.used / max(1, u.total))})
        except OSError:
            continue
    return out


def cpu_name() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except Exception:
        return platform.processor() or platform.machine() or "unknown CPU"


def battery_info() -> dict:
    try:
        class _POWER(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                        ("BatteryLifePercent", ctypes.c_byte), ("Reserved1", ctypes.c_byte),
                        ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
        p = _POWER()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(p)):
            return {
                "on_ac": int(p.ACLineStatus) == 1,
                "percent": int(p.BatteryLifePercent),
            }
    except Exception:
        pass
    return {}


def gpu_info() -> list[str]:
    try:
        flags = 0x08000000 if os.name == "nt" else 0
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
            capture_output=True, text=True, timeout=8, creationflags=flags,
        )
        return [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()][:3]
    except Exception:
        return []


def run(inp: dict) -> dict:
    _sdk.emit_progress("Checking the systems...")
    info: dict = {
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "hostname": socket.gethostname(),
        "python": platform.python_version(),
        "cpu": cpu_name(),
        "cpu_cores": os.cpu_count(),
        "memory": memory_info(),
        "disks": disk_info(),
        "gpu": gpu_info(),
        "battery": battery_info(),
    }

    # Jarvis's own status
    jarvis: dict = {}
    try:
        root = Path(os.environ.get("JARVIS_ROOT") or _sdk.project_root())
        cfg_path = Path(os.environ.get("JARVIS_CONFIG_PATH") or (root / "config.yaml"))
        if cfg_path.exists():
            sys.path.insert(0, str(root))
            from core.tts import JarvisVoice
            cfg = _sdk.load_config()
            jarvis["voice"] = JarvisVoice(cfg).describe()
            try:
                from core.brain import JarvisBrain
                b = JarvisBrain(cfg)
                jarvis["llm"] = f"{b.backend} ({'available' if b.available else 'not installed'})"
            except Exception as exc:
                jarvis["llm"] = f"unavailable ({exc})"
            skills_dir = root / "skills"
            jarvis["skills"] = sorted(p.parent.name for p in skills_dir.glob("*/skill.yaml"))
    except Exception as exc:
        jarvis["error"] = str(exc)
    info["jarvis"] = jarvis

    mem = info["memory"]
    parts = [f"This is {info['hostname']} running {info['os']}."]
    parts.append(f"CPU: {info['cpu']} with {info['cpu_cores']} logical cores.")
    if mem:
        parts.append(f"Memory: {mem['free_gb']} GB free of {mem['total_gb']} GB ({mem['used_percent']}% in use).")
    for d in info["disks"][:3]:
        parts.append(f"Drive {d['drive']}: {d['free_gb']} GB free of {d['total_gb']} GB.")
    if info["gpu"]:
        parts.append("Graphics: " + ", ".join(info["gpu"]) + ".")
    bat = info["battery"]
    if bat and 0 <= bat.get("percent", 101) <= 100:
        parts.append(f"Battery at {bat['percent']}% ({'on mains power' if bat.get('on_ac') else 'on battery'}).")
    if jarvis.get("voice") or jarvis.get("llm"):
        sk = jarvis.get("skills") or []
        parts.append(f"Jarvis status: voice {jarvis.get('voice', 'n/a')}; language model {jarvis.get('llm', 'n/a')}; {len(sk)} skills installed.")

    return {"ok": True, "message": " ".join(parts), "data": info}


if __name__ == "__main__":
    _sdk.main(run)
