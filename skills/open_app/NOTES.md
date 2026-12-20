# Open Application — how Jarvis does it

- Alias table (`ALIASES`) maps friendly names (notepad, calculator, paint, file
  explorer, settings, cmd, terminal, chrome, edge, vscode, blender, word, excel…)
  to executables or shell URIs (`ms-settings:`, `ms-clock:`, `ms-windows-store:`).
- Fallback chain: alias → Start Menu `.lnk` search → `shutil.which` → Windows
  “App Paths” registry → `os.startfile(name)` (ShellExecute).
- Runtime launch uses `os.startfile` for `.lnk` / shell targets, or
  `subprocess.Popen([exe], creationflags=DETACHED_PROCESS)` for real exes,
  with `cwd` = exe folder; `.cmd` shims (e.g. `code.cmd`) are run through
  `cmd.exe /c`.
- `skills.open_app.dry_run: true` (or `context.dry_run`) reports what would be
  launched without launching it.
- Links (`http://…`) are deliberately refused here: open a browser by name, or
  ask Jarvis to research the link (which requires internet permission).
