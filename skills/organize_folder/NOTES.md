# Organize Folder — how Jarvis does it

- Finds the target folder from the conversation: quoted path → drive-letter
  path → `~/…` / `%USERPROFILE%` → known shell folder names (Downloads, Desktop,
  Documents, Pictures, Music, Videos). Refuses drive roots and the home folder.
- Skips subfolders, hidden files, `desktop.ini`, `Thumbs.db`, shortcuts
  (`.lnk`, `.url`), partial downloads (`.tmp`, `.part`, `.crdownload`).
- Categories (by extension, case-insensitive): Images, Documents, Videos,
  Audio, Archives, Code, Installers, Other.
- Never overwrites: destination collisions become `name (2).ext`.
- Every successful move is recorded in
  `logs/skills/folder_moves/moves_<timestamp>.json` = undo log
  (`[{"src": ..., "dst": ...}]`); to undo, move `dst` back to `src`.
- Dry run: `skills.organize_folder.dry_run: true` or `context.dry_run`.
