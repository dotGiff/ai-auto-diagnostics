# Raspberry Pi

A Pi in the car starts an agent session at boot (reachable from your phone) and logs every drive by itself: the log
starts at key on and stops after key off. `autodiag pi` sets this up with two systemd user services.

Everything here runs as your normal user. Only the `sudo` steps below ask for your password: installing packages,
the serial port group, turning on linger, and the optional password-free power off.

## Set up from a fresh card

1. Write Raspberry Pi OS Lite (64-bit, Bookworm or newer) with Raspberry Pi Imager. In its settings, set a user name,
   turn on SSH, and add the Wi-Fi you will have in the car (usually your phone's hotspot).
2. Boot the Pi, log in over SSH, and install tmux (the agent runs in it) and a voice for spoken cues:

   ```sh
   sudo apt update && sudo apt install -y tmux espeak-ng
   ```

3. Let your user open the adapter's serial port, then log out and back in:

   ```sh
   sudo usermod -aG dialout $USER
   ```

4. Install uv and autodiag:

   ```sh
   curl -LsSf https://astral.sh/uv/install.sh | sh
   uv tool install ai-auto-diagnostics
   ```

   Both land in `~/.local/bin`. Log out and back in if `autodiag` isn't found.
5. Install your agent and sign in to it once by hand. The default is Claude Code with Remote Control (see
   [Settings](#settings) for another agent).
6. Set up the data home and your car:

   ```sh
   autodiag init
   autodiag car new my-car --year 2015 --make Example --model "Demo Wagon" --set-default
   ```

   Moving from car-diag instead: copy the old checkout to the Pi and run `autodiag migrate <old-checkout>`.
7. Install the services, for that car:

   ```sh
   autodiag pi install --vehicle my-car
   ```

   Install starts the watcher and checks it is still running two seconds later; if not, it says so and how to see
   why. With `--set-default` above, `autodiag pi install` alone picks the same car. `--no-drive` installs the agent
   session only, with no drive log at key on.
8. Let your services start at boot without a login (install says so when it is still off):

   ```sh
   sudo loginctl enable-linger $USER
   ```

9. Optional: let the agent power off and reboot the Pi from your phone without a password:

   ```sh
   autodiag pi power-setup
   ```

Reboot. About a minute later the agent session shows up in your phone's agent app and the Pi says "autodiag ready."
(or "autodiag ready, but no internet. Turn on the hotspot." when it found none within 3 minutes).

## Every day

| What | Command |
| --- | --- |
| Is everything running? | `autodiag pi status` |
| See the agent's terminal | `tmux attach -t autodiag` (leave it running: Ctrl-b, then d) |
| Upgrade autodiag now | `autodiag pi update`, then `systemctl --user restart autodiag-agent.service` |
| Power off | `autodiag pi off` (unplug when the green light stops blinking) |
| Reboot | `autodiag pi reboot` |
| Change the car | `autodiag pi install --vehicle other-car` |
| Boot log | `~/.cache/autodiag/pi-boot.log` (the last line is in `autodiag pi status`) |
| Watcher log | `journalctl --user -u autodiag-drive.service` |

The Pi has no battery clock. Until it syncs time over the internet, boot log lines are marked `(clock not synced)`.

## Settings

In `config.toml` in the data home, or the env var (env wins):

```toml
[pi]
update = false   # true: at each boot, `uv tool upgrade ai-auto-diagnostics` before the agent starts; env AUTODIAG_PI_UPDATE

[agent]
pi_command = "claude --remote-control autodiag"   # the agent session started at boot; env AUTODIAG_PI_AGENT
```

- `pi_command` runs in tmux in the data home, with `~/.local/bin` on PATH. Put the session name you want to see in
  your phone's app in it. When the agent exits, the window drops to a shell, so the session stays attachable.
- With `update = true`, a failed upgrade (offline, a bad release) never stops the boot: the agent starts on the
  version already installed, the Pi says "Update failed. Using the old version.", and the reason is in the boot log.
  Updates are off by default: nothing changes on the Pi unless you run `autodiag pi update`.
- The drive log's own settings are in [data-format.md](data-format.md#configtoml).
- The services read the data home that was in effect when you ran `autodiag pi install` (it is written into them
  as `AUTODIAG_HOME`). Run install again after moving it.

## What install writes

Every file and folder `autodiag pi` can create, so you can check that uninstall leaves nothing behind. `autodiag pi
install --json` lists them too, under `installed_paths`.

| Path | Written by |
| --- | --- |
| `~/.config/systemd/user/autodiag-agent.service` | `install` |
| `~/.config/systemd/user/autodiag-drive.service` | `install` (not with `--no-drive`) |
| `~/.config/systemd/user/default.target.wants/autodiag-agent.service` | `install` (a link, made by `systemctl --user enable`) |
| `~/.config/systemd/user/default.target.wants/autodiag-drive.service` | `install` (a link, as above) |
| `~/.config/systemd/user/default.target.wants/`, `~/.config/systemd/user/`, `~/.config/systemd/`, `~/.config/` | `install`, each only if it was not there |
| `~/.cache/autodiag/pi-boot.log` | `boot` and `update` (one line per step) |
| `~/.cache/autodiag/`, `~/.cache/` | `boot` and `update`, each only if it was not there |
| `/etc/polkit-1/rules.d/50-autodiag-power.rules` | `power-setup` (with sudo) |

`$XDG_CONFIG_HOME` and `$XDG_CACHE_HOME` replace `~/.config` and `~/.cache` when set. Not written by `autodiag pi`:
linger (`sudo loginctl enable-linger`) and the packages, uv and autodiag from the setup steps.

`autodiag pi uninstall` disables both services and removes both units, their links, the boot log, and each folder
above that is left empty (an empty one that was there before install goes too). It stops the agent session last, so
running it from the agent works: the session ends when uninstall is done. It leaves linger on (undo: `sudo loginctl disable-linger $USER`) and leaves the power rule
(undo: `autodiag pi power-remove`). A drive the watcher started keeps logging until you stop it.

To check a spare card: list `find ~ | sort` and `sudo find /etc/polkit-1 | sort` before, run install, reboot once,
then uninstall and `autodiag pi power-remove`, and list again. Expect only what the agent, tmux and any drive log
wrote while it ran (the agent's own settings, `vehicles/<car>/logs/` in the data home); nothing from the table
above.

## Moving from car-diag's Pi scripts

| car-diag | autodiag |
| --- | --- |
| `pi/autostart.sh install`, `uninstall`, `status` | `autodiag pi install`, `uninstall`, `status` |
| `pi/autodrive.sh install <car>` | `autodiag pi install --vehicle <car>` (one install sets up both services) |
| `pi/autostart.sh run` | `autodiag pi boot` (the agent service runs it) |
| `pi/autostart.sh update main` | `autodiag pi update` |
| `pi/power.sh off`, `reboot` | `autodiag pi off`, `reboot` |
| `pi/power.sh setup`, `remove` | `autodiag pi power-setup`, `power-remove` |
| update mode `main` (`git pull` at boot) | `[pi] update = true` (`uv tool upgrade` at boot) |
| `CAR_DIAG_UPDATE=main` / `off` | `AUTODIAG_PI_UPDATE=on` / `off` |
| `CAR_DIAG_NO_PULL=1` | `AUTODIAG_PI_UPDATE=off` |
| `CAR_DIAG_RC_NAME` | the name inside `[agent] pi_command` |
| tmux session `car` | tmux session `autodiag` |
| `car-diag-claude.service`, `car-diag-autodrive.service` | `autodiag-agent.service`, `autodiag-drive.service` |

The old services can stay installed but disabled while you try the new ones: `systemctl --user disable --now
car-diag-autodrive.service car-diag-claude.service`. Going back is the reverse: disable the autodiag services and
enable the old ones.
