---
id: 33
title: autodiag pi install, uninstall, status
release: 0.2
status: built, qa passed 2026-12-15; owner checks install --no-drive and uninstall on the real Pi (no spare card, his call 2026-12-15)
depends_on: 32
---
## Why
0.2 slice 2. Replace `pi/autostart.sh`, `pi/autodrive.sh` and `pi/power.sh` from the old repo.

## Scope
1. `autodiag pi install|uninstall|status`: writes the systemd user units from templates in the package
   (key-on watcher running `autodiag drive auto run`; the agent session at boot), enables them, and reports.
2. The agent command comes from `config.toml` (`[agent]`; default `claude --remote-control <name>`), never
   hard-coded.
3. Updates: `uv tool upgrade ai-auto-diagnostics` (an `update` setting, off or on at boot). No `git pull`.
4. Power (shutdown, reboot) as in `pi/power.sh`.
5. docs/raspberry-pi.md: setup from a fresh Pi OS card.
6. Tests run the installer against a temp home with `systemctl` faked.

## Done when
- Install then uninstall on a spare SD card or Pi image leaves no stray files (the owner runs it; list every
  file the installer writes so it can be checked).
- Fake-systemctl tests cover install, uninstall, status and a second install.
