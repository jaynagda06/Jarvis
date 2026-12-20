# System Info — how Jarvis does it

All local, no internet required:
- OS / Python: `platform.system/release/version`, `platform.python_version()`.
- CPU name: `HARDWARE\DESCRIPTION\System\CentralProcessor\0` registry value
  `ProcessorNameString`; logical cores via `os.cpu_count()`.
- Memory: `kernel32.GlobalMemoryStatusEx` via `ctypes` (total / available / % used).
- Disks: `shutil.disk_usage` on each existing drive letter.
- GPU: `Get-CimInstance Win32_VideoController` via PowerShell (ignored if slow).
- Battery: `kernel32.GetSystemPowerStatus`.
- Jarvis status: voice engine (`JarvisVoice.describe()`), LLM backend availability,
  and the skills installed under `skills/*/skill.yaml`.
