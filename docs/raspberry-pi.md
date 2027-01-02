# Raspberry Pi

A Pi in the car starts an agent session at boot (reachable from your phone) and logs every drive by itself: the log
starts at key on and stops after key off. `autodiag pi` sets this up with two systemd user services. A
third, off unless you ask for it, answers [a phone app's requests for live gauges](#live-gauges-on-your-phone).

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
7. Install the services:

   ```sh
   autodiag pi install
   ```

   Install starts the watcher and checks it is still running two seconds later; if not, it says so and how to see
   why. It takes no car: the watcher follows the adapter, and the logger reads the car's VIN. When a drive ends it is
   filed under the saved car with that VIN. A drive whose car isn't sure, like the first one of a car with no VIN on
   file, waits until you say which car it was: `autodiag car file` lists what waits. `--no-drive` installs the agent session only, with no drive log at key on.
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
| Is everything running? | `autodiag pi status` (it says when the key-on watcher can't reach the adapter, since when and why) |
| See the agent's terminal | `tmux attach -t autodiag` (leave it running: Ctrl-b, then d) |
| Is there a new version? | `autodiag pi update --check` (or ask the agent; it changes nothing) |
| Update autodiag now | `autodiag pi update` (or let the Pi do it: [Updates](#updates)) |
| Power off | `autodiag pi off` (unplug when the green light stops blinking) |
| Reboot | `autodiag pi reboot` |
| Which drives wait for their car? | `autodiag car file` |
| Say which car a drive was (one you own, or a listing) | `autodiag car file <name> <drive>`, during the drive too |
| Let the agent ask you | ask it about the drive once you have parked: it finds the question in `autodiag drive status --json`. A data home made by 0.6 or older has an `AGENTS.md` without this rule, and autodiag never rewrites that file; the skills have it |
| Move a drive that is under the wrong car | `autodiag car file <name> <drive> --from <car>` |
| Boot log | `~/.cache/autodiag/pi-boot.log` (the last line is in `autodiag pi status`) |
| Watcher log | `journalctl --user -u autodiag-drive.service` |
| Phone server log, when it is on | `journalctl --user -u autodiag-serve.service` |
| Update log, when updates are on | `journalctl --user -u autodiag-update.service` |

The Pi has no battery clock. Until it syncs time over the internet, boot log lines are marked `(clock not synced)`.
Once online, boot waits up to 90 seconds for the clock to sync before it starts the agent: on a stale clock the
agent's login can be rejected (remote control says "Claude.ai login was rejected"). If it never syncs, the agent
starts anyway; once the clock is right, `systemctl --user restart autodiag-agent.service` brings remote control up.
An iPhone hotspot shows the Pi only with Maximize Compatibility on (2.4 GHz).

Each key-on poll sets the adapter up with `ATD`, `ATS1` and `ATTP`. Some cheap ELM327 clones answer `?` to these.
On one of those every poll fails with `adapter_setup_failed` and drives never start by themselves; use a genuine
ELM327 or an STN adapter (see [adapters.md](adapters.md)).

## Settings

In `config.toml` in the data home, or the env var (env wins):

```toml
[pi]
update = false   # true: the Pi updates itself; run `autodiag pi install` after a change; env AUTODIAG_PI_UPDATE
serve = false    # true: `autodiag pi install` adds the phone server; run it again after a change; env AUTODIAG_PI_SERVE

[agent]
pi_command = "claude --remote-control autodiag"   # the agent session started at boot; env AUTODIAG_PI_AGENT
```

- `pi_command` runs in tmux in the data home, with `~/.local/bin` on PATH. Put the session name you want to see in
  your phone's app in it. When the agent exits, the window drops to a shell, so the session stays attachable.
- Updates are off by default: nothing changes on the Pi unless you run `autodiag pi update`. Set `update` in the file:
  the services don't see an env var from your shell.
- The drive log's own settings are in [data-format.md](data-format.md#configtoml).
- The services read the data home that was in effect when you ran `autodiag pi install` (it is written into them
  as `AUTODIAG_HOME`). Run install again after moving it.

## Updates

With `update = true` under `[pi]` in `config.toml`, and then `autodiag pi install`, the Pi updates itself:

1. Once after each boot, as soon as the Pi's network connects, it asks PyPI for a newer version. The request says
   nothing about you or your car. A hotspot you turn on much later is fine: it waits for the connection, and sends
   nothing meanwhile. If PyPI doesn't answer, or the download is cut short, because the hotspot dropped or has no
   internet, it tries again: at once at the next connection, or after some minutes on one that stays.
2. It downloads the new version into a folder of its own and checks that it starts there. This can happen during a
   drive, at the lowest priority. The installed version isn't touched.
3. It switches to the new version, which takes seconds and needs no internet. Never during a drive: then the next
   boot switches, before the key-on watcher starts, or `autodiag pi update` does once the drive has ended.
4. It sets the services up again (with or without the key-on watcher, as before) and restarts the watcher and the
   phone server. The agent session goes on; it uses the new version from its next command.

`autodiag pi status` shows the version, the last look, whether it still waits for a connection, a version that waits for
a drive to end, and the last failure with its fix. It also says when the disk is full now, and when the key-on watcher
or the phone server doesn't run or was started again after a crash in the last 5 minutes, with the command that shows
why. Each change is also one line in the boot log.

- **Is there one?** `autodiag pi update --check` compares your version with the newest on PyPI and gives the command to
  update. It changes nothing and works with `update = false`, during a drive and on a Mac. It says when one is
  running now. You can also ask the agent: it runs the check and updates only when you say so. A data home made by 0.7
  or older has an `AGENTS.md` without this; the agent finds it in `autodiag pi --help`.
- **Now:** `autodiag pi update` does all of it at once, also with `update = false`. During a drive it downloads and
  says that the switch comes later.
- **Off:** set `update = false` and run `autodiag pi install`.
- **A version that doesn't start** on your Pi is never switched to. The Pi tries it again after
  the next boot.
- **A full disk:** the Pi deletes what it had downloaded, since drive logs need the space, and tries again after the
  next boot. Free some space and run `autodiag pi update` to do it sooner.
- **"Couldn't make a secure connection":** usually the Pi's clock is wrong. It sets itself once there is internet, and
  the Pi then looks again.
- **How it waits:** `autodiag-update.service` runs from boot until one look for a new version got through. It listens to
  `nmcli monitor` (NetworkManager, which Raspberry Pi OS has) and reads the kernel's list of routes every 10 seconds;
  without NetworkManager, only the routes. When the hotspot is connected but has no internet, as when the phone lost
  its signal, it asks for PyPI's address after 2 minutes, then after 5, then every 10, and looks again once it gets
  one. A download that the internet cuts short 5 times waits for the next boot, or for `autodiag pi update`.
- **Power lost during the switch** can leave autodiag half replaced. The next boot repairs it before the watcher
  starts, from what was downloaded, without internet. If it can't, install it again with the command that
  `autodiag pi status` gives. If autodiag doesn't even start: `uv tool install --force
  --refresh-package ai-auto-diagnostics ai-auto-diagnostics` (with your extras, such as
  `'ai-auto-diagnostics[voice]'`), then `autodiag pi install`.
- **Only for `uv tool install`** on a machine with systemd. A fixed version (`ai-auto-diagnostics==0.7.0`) stays;
  `pi status` says so. On a Mac, upgrade with `uv tool upgrade --no-cache ai-auto-diagnostics`.
  For any other install, `autodiag pi update --check` gives the whole command, services included.
- An update writes the service files again. Keep your own changes with `systemctl --user edit <service>`, which puts
  them in a file beside it. A service you disabled stays off: the watcher, the phone server, the agent or the
  updates (`systemctl --user disable --now autodiag-serve.service`). `autodiag pi install` turns them on again.
- The Pi never goes back to an older version by itself. To do that: `systemctl --user disable
  autodiag-update.service`, `uv tool install --force ai-auto-diagnostics==<version>`, then `autodiag pi install`. Don't
  skip the first for 0.8.0: with both versions' way to start the updates, the Pi can boot without the watcher, the phone
  server or the agent.
- Version 0.7 and older only upgraded at boot. With `update = true` such a Pi gets its last upgrade that way. The
  boot after that sets this up, and from the next one on it updates itself as above.
- Version 0.8.0 looked a minute after boot, with a timer, and gave up after 3 minutes without internet. The update, or
  `autodiag pi install`, takes that timer away. If you had disabled it, the updates stay off.

## Live gauges on your phone

`autodiag serve` answers a phone app's requests for live gauges from the running drive's log ([what it
answers](phone-server.md)). It only reads: it never opens the adapter and sends nothing to the car. The Pi can keep it
running for you. It is off unless you turn it on.

### Turn it on

1. In `config.toml` in the data home, under the `[pi]` header:

   ```toml
   [pi]
   serve = true
   ```

2. Run install again, the way you did the first time (with `--no-drive` if you used it):

   ```sh
   autodiag pi install
   ```

3. Check it:

   ```sh
   autodiag pi status                         # autodiag-serve.service: enabled, active
   curl -s http://127.0.0.1:8787/v1/live      # what the running service answers
   autodiag serve --once                      # the same answer worked out afresh, whether or not the service runs
   ```

   With no drive running, `state` is `waiting` (the key-on watcher will start one) or `off`.

It starts at every boot, starts again 10 seconds after it stops, and runs at a lower priority than the drive log. If
its port is taken it stays stopped, and `autodiag pi status` says so and how to see why; the drive log and the key-on
watcher carry on. Pick another port with `port` under `[serve]` in `config.toml`, then run install again. If `serve`
holds something other than `true` or `false`, install says so and leaves the phone server as it was.

To turn it off, set `serve = false` and run install again: that stops the service and removes it.

### Reach it from your phone with Tailscale

The server answers on the Pi only, so nobody on the same Wi-Fi or hotspot can open it. [Tailscale](https://tailscale.com)
is a private network between your own devices, and can pass your phone's requests on to it. autodiag never installs,
runs or changes Tailscale: these steps are yours. There is no login on the server, so every person and device your
Tailscale network lets reach the Pi can read the gauges.

**Turning on HTTPS puts the Pi's name and your Tailscale network's name on a public list, for good.** Every HTTPS
certificate is on it, and nothing takes an entry off again. It lets nobody in, but anyone can read the names. So give
the Pi a name that says nothing about you or the car, such as `demo-pi`, before step 3.

1. Install Tailscale on the Pi and sign in. `up` prints an address: open it in a browser.

   ```sh
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   sudo tailscale set --hostname=demo-pi
   ```

2. Install the Tailscale app on your phone and sign in to the same account.
3. In Tailscale's admin console, on the DNS page, turn on MagicDNS if it is off (it gives each device a name), then
   under HTTPS Certificates choose Enable HTTPS.
4. Pass requests on to the server, and see the address it gives the Pi:

   ```sh
   sudo tailscale serve --bg 8787
   tailscale serve status
   ```

   Use your own port if you changed `[serve] port`. `--bg` keeps it on after a reboot.
5. On the phone, open `https://demo-pi.example-name.ts.net/v1/live`, with the address from step 4 in place of this
   made-up one. That address, without `/v1/live`, is the one a phone app needs.

Use `tailscale serve`, not `tailscale funnel`: Funnel opens the address to the whole internet. A device's sign-in to
Tailscale runs out after up to 180 days; to keep the Pi signed in, choose Disable Key Expiry in its menu on the admin
console's Machines page.

To undo each step:

| Undo | How |
| --- | --- |
| Passing requests on | `sudo tailscale serve reset` (removes everything `tailscale serve` was set up to do on the Pi) |
| HTTPS | admin console, DNS page, Disable HTTPS. The names stay on the public list |
| MagicDNS | admin console, DNS page, Disable MagicDNS |
| Signing in | `sudo tailscale logout`, then remove the Pi on the admin console's Machines page |
| Installing | `sudo apt-get remove tailscale`, then `sudo rm /var/lib/tailscale/tailscaled.state` |

`autodiag pi uninstall` doesn't touch any of this.

## What install writes

Every file and folder `autodiag pi` can create, so you can check that uninstall leaves nothing behind. `autodiag pi
install --json` lists them too, under `installed_paths`.

| Path | Written by |
| --- | --- |
| `~/.config/systemd/user/autodiag-agent.service` | `install` |
| `~/.config/systemd/user/autodiag-drive.service` | `install` (not with `--no-drive`) |
| `~/.config/systemd/user/autodiag-serve.service` | `install` (only with `[pi] serve = true`) |
| `~/.config/systemd/user/autodiag-update.service` | `install` (only with `[pi] update = true`) |
| `~/.config/systemd/user/default.target.wants/autodiag-agent.service` | `install` (a link, made by `systemctl --user enable`) |
| `~/.config/systemd/user/default.target.wants/autodiag-drive.service` | `install` (a link, as above) |
| `~/.config/systemd/user/default.target.wants/autodiag-serve.service` | `install` (a link, as above) |
| `~/.config/systemd/user/default.target.wants/autodiag-update.service` | `install` (a link, as above) |
| `~/.config/systemd/user/default.target.wants/`, `~/.config/systemd/user/`, `~/.config/systemd/`, `~/.config/` | `install`, each only if it was not there |
| `~/.cache/autodiag/pi-boot.log` | `boot` and updates (one line per step) |
| `~/.cache/autodiag/update/` | updates: the version downloaded, uv's downloads, what the last look found |
| `~/.cache/autodiag/`, `~/.cache/` | `boot` and updates, each only if it was not there |
| `/etc/polkit-1/rules.d/50-autodiag-power.rules` | `power-setup` (with sudo) |

`$XDG_CONFIG_HOME` and `$XDG_CACHE_HOME` replace `~/.config` and `~/.cache` when set. Not written by `autodiag pi`:
linger (`sudo loginctl enable-linger`) and the packages, uv and autodiag from the setup steps.

`autodiag pi uninstall` disables the services and removes their units, their links, the boot log, the updates folder, and each folder
above that is left empty (an empty one that was there before install goes too). It stops the agent session last (if it is running), so
running it from the agent works: the session ends when uninstall is done. It leaves linger on (undo: `sudo loginctl disable-linger $USER`) and leaves the power rule
(undo: `autodiag pi power-remove`). A drive the watcher started keeps logging until you stop it.

To check a spare card: list `find ~ | sort` and `sudo find /etc/polkit-1 | sort` before, run install, reboot once,
then uninstall and `autodiag pi power-remove`, and list again. Expect only what the agent, tmux and any drive log
wrote while it ran (the agent's own settings, `vehicles/<car>/logs/` in the data home); nothing from the table
above.

## Sync your data with a private git repo

autodiag has no sync of its own: the data home is a plain folder. One way to get drive logs from the Pi to your Mac
is a private git repo. The Pi commits and pushes new files every 15 minutes, and the Mac pulls them.

The data home holds your cars' VINs, scans, drive logs and voice notes. Keep the repo private. Never push it to
autodiag's code repo or a fork of it. The sync script below stops if any of `origin`'s URLs holds
`ai-auto-diagnostics`, but it can't tell whether a repo is private, and a fork under another name gets past it:
check the repo's settings yourself. Everything you push stays in the repo's history, even after you delete the file.

### 1. Make the repo

On GitHub or any git host, make an empty private repo, for example `autodiag-data`, with no README. The examples
below use `git@github.com:you/autodiag-data.git`; put in your own.

### 2. Give the Pi a deploy key

A deploy key opens one repo only, so the Pi can't reach your other repos. On the Pi:

```sh
mkdir -p -m 700 ~/.ssh
ssh-keygen -t ed25519 -N "" -C autodiag-pi -f ~/.ssh/autodiag_data
cat ~/.ssh/autodiag_data.pub
```

Add the printed key in the repo's Settings, Deploy keys, and tick "Allow write access". If the Pi is lost, delete the
key there. Some git hosts have no deploy keys; there, use an account or access token that can reach this one repo only.

Then save the host's key, after checking it. Print its fingerprint:

```sh
ssh-keyscan -t ed25519 github.com 2>/dev/null | ssh-keygen -lf -
```

Compare it with the fingerprints your git host publishes (GitHub lists them in its docs under "GitHub's SSH key
fingerprints"; use your own host's name in place of `github.com`). Only if they match:

```sh
ssh-keyscan -t ed25519 github.com 2>/dev/null >> ~/.ssh/known_hosts
```

### 3. Make the data home a repo (on the Pi)

```sh
cd ~/autodiag
git init -b main
git config user.name "autodiag pi"
git config user.email pi@example.com
git config core.sshCommand "ssh -i ~/.ssh/autodiag_data -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=20 -o ServerAliveInterval=15"
cat > .gitignore <<'EOF'
/config.toml
/.adapter.lock
/.protocol.json
/.leak_hunt.json
/unfiled/
.drive.json
.auto_drive.json
auto_drive.log
*_memo.mka
.*.tmp
.DS_Store
EOF
git add -A
git commit -q -m "data home"
git remote add origin git@github.com:you/autodiag-data.git
git push -u origin main
```

What the `.gitignore` leaves out, and why:

| Left out | Why | Lost if the Pi dies? |
| --- | --- | --- |
| `config.toml` | each machine's own settings (the mic device, the agent command) | no: `autodiag init` writes a fresh one; redo your edits |
| `.adapter.lock` | held while a command uses the adapter on this machine | no: nothing in it |
| `.protocol.json` | the protocol this machine's adapter should try first | no: only a hint |
| `.leak_hunt.json` | the last leak hunts on this machine, for `autodiag lean mark` | no: only which was last |
| `unfiled/` | drives that are running, or that wait until you say which car they are of: answer on the Pi with `autodiag car file`, and each one syncs from its car's folder | **yes**, until you answer |
| `.drive.json`, `.auto_drive.json` | what is running on this machine now; on the Mac it would look like a drive in progress | no: only live state |
| `.*.tmp` | half-written state files autodiag renames into place a moment later | no: the finished file syncs |
| `.DS_Store` | Finder's own files on the Mac | no: Finder makes them again |
| `auto_drive.log` | the key-on watcher's log: it grows for as long as the watcher runs, and each change would be a new copy in the history | yes, but it is only for finding faults in the watcher |
| `*_memo.mka` | drive voice memos: large audio | **yes**: the audio can't be rebuilt |

The memo's remarks sync in `<drive>_memo_notes.csv`, written by `autodiag drive stop` when the voice extra is
installed. Without it on the Pi, the audio is the only copy of your memos: copy it off by hand (`scp`), or delete the
`*_memo.mka` line to sync it too. Everything else syncs: scans, logs, reports, photos, scorecards and car profiles.

### 4. The sync script

Put it on both machines:

```sh
mkdir -p ~/.local/bin
cat > ~/.local/bin/autodiag-sync <<'EOF'
#!/bin/sh
# Commit what is new in the data home, rebase on the remote, push. Never forces.
set -eu
say() { echo "autodiag-sync: $*" >&2; }
cd "${AUTODIAG_HOME:-$HOME/autodiag}"
if [ "$(git rev-parse --show-toplevel 2>/dev/null)" != "$(pwd -P)" ]; then
  say "$(pwd -P) is not a git repo of its own (see step 3). Stopped."
  exit 2
fi
urls=$(git remote get-url --all origin && git remote get-url --push --all origin)
case "$(printf '%s\n' "$urls" | tr '[:upper:]' '[:lower:]')" in
  *ai-auto-diagnostics*) say "origin is autodiag's code repo, not your private data repo. Stopped."; exit 2 ;;
esac
# one run at a time: a run that finds another one going exits quietly
gitdir=$(git rev-parse --git-dir)
if command -v flock >/dev/null; then
  exec 9>"$gitdir/autodiag-sync.lock"
  flock -n 9 || exit 0
else
  lock="$gitdir/autodiag-sync.lockdir"
  [ -z "$(find "$lock" -prune -mmin +30 2>/dev/null)" ] || rmdir "$lock"  # left by a power cut
  mkdir "$lock" 2>/dev/null || exit 0
  trap 'rmdir "$lock"' EXIT
fi
in_rebase() { [ -d "$(git rev-parse --git-path rebase-merge)" ] || [ -d "$(git rev-parse --git-path rebase-apply)" ]; }
if in_rebase; then
  say "a rebase is in progress. Finish it (see Conflicts), then run again."
  exit 1
fi
# a file to sync changed in the last 2 minutes: a drive is logging, so wait for it to end
if git ls-files -z -m -o --exclude-standard | xargs -0 -I{} find ./{} -prune -mmin -2 2>/dev/null | grep -q .; then
  echo "autodiag-sync: files are still being written. Waiting for the next run."
  exit 0
fi
git add -A
git diff --cached --quiet || git commit -q -m "sync $(date '+%Y-%m-%d %H:%M')"
if ! git fetch -q origin; then
  say "fetch failed (offline? see git's message above). Your commit stays here for the next run."
  exit 1
fi
if ! git merge-base HEAD '@{u}' >/dev/null 2>&1; then
  say "this repo and origin share no history (was origin changed?). Nothing was changed. See Starting over."
  exit 1
fi
if ! git rebase -q --no-fork-point '@{u}'; then
  if in_rebase; then
    git rebase --abort
    say "this machine and the remote changed the same file. Nothing was lost. See Conflicts."
  else
    say "rebase failed (see git's message above). Nothing was lost."
  fi
  exit 1
fi
git push -q origin HEAD || { say "push failed (offline? see git's message above). Next run tries again."; exit 1; }
EOF
chmod +x ~/.local/bin/autodiag-sync
```

It runs one copy at a time, and waits while a drive is still writing, so each drive goes into the history once,
not as a new copy every 15 minutes. Then it commits, so the rebase never meets loose changes, fetches, rebases on
the remote and pushes. It stops without changing anything if the data home sits inside another repo (your home
folder's dotfiles, say), or if origin's history has nothing in common with yours. With no internet the
commit waits on the Pi for the next run. It never forces a push, so one machine can't wipe the other's files.

### 5. Run it every 15 minutes (on the Pi)

```sh
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/autodiag-sync.service <<'EOF'
[Unit]
Description=Commit and push the autodiag data home

[Service]
Type=oneshot
TimeoutStartSec=10min
ExecStart=%h/.local/bin/autodiag-sync
EOF
cat > ~/.config/systemd/user/autodiag-sync.timer <<'EOF'
[Unit]
Description=Sync the autodiag data home every 15 minutes

[Timer]
OnBootSec=5min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now autodiag-sync.timer
```

Linger (setup step 8) keeps the timer running with no one logged in. If your data home is not `~/autodiag`, add
`Environment=AUTODIAG_HOME=/path/to/it` under `[Service]`.

| What | Command |
| --- | --- |
| Sync now, say right after a drive | `systemctl --user start autodiag-sync.service` |
| When it runs next | `systemctl --user list-timers autodiag-sync.timer` |
| Its log | `journalctl --user -u autodiag-sync.service` |
| Turn it off | `systemctl --user disable --now autodiag-sync.timer` |

These two units are yours, not `autodiag pi`'s: `autodiag pi uninstall` leaves them. To remove them, turn the timer
off and delete both files.

### 6. On the Mac

Your own SSH key, with access to the repo, does the Mac's side. If you already have a data home on the Mac, move it
aside first (`mv ~/autodiag ~/autodiag-old`), then copy what you want to keep into the clone. Clone by hand, so ssh
can ask you to check the host's key the first time.

```sh
git clone git@github.com:you/autodiag-data.git ~/autodiag
git -C ~/autodiag config user.name "autodiag mac"
git -C ~/autodiag config user.email mac@example.com
git -C ~/autodiag config core.sshCommand "ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15"
autodiag init
```

The two identity lines keep your Mac's own name and email out of the history. The ssh line, for this repo only,
makes a dead connection fail instead of hang, and never stops to ask for anything. `autodiag init` writes this
Mac's own `config.toml` and keeps every file already there. Install the sync script
(step 4), then run `autodiag-sync` whenever you want the Pi's drives; it also sends the Mac's new scans back.

To run it every 15 minutes instead, add a launchd job:

```sh
mkdir -p ~/Library/LaunchAgents ~/Library/Logs
cat > ~/Library/LaunchAgents/local.autodiag-sync.plist <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>local.autodiag-sync</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>exec "$HOME/.local/bin/autodiag-sync" &gt;&gt;"$HOME/Library/Logs/autodiag-sync.log" 2&gt;&amp;1</string>
  </array>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
EOF
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.autodiag-sync.plist
```

Turn it off with `launchctl bootout gui/$(id -u)/local.autodiag-sync`; turn it off before you change the file and
bootstrap it again. The job doesn't see `AUTODIAG_HOME` from your shell: if your data home is not `~/autodiag`, add
`<key>EnvironmentVariables</key><dict><key>AUTODIAG_HOME</key><string>/path/to/it</string></dict>` to the file.
It also needs a key it can use without asking. For a key with a passphrase, add it to the keychain (`ssh-add
--apple-use-keychain`) and put `UseKeychain yes` and `AddKeysToAgent yes` under your git host's `Host` entry in
`~/.ssh/config`, so it still works after a restart. Its output goes to `~/Library/Logs/autodiag-sync.log`.

### Conflicts

autodiag writes captures as new files with a time in the name, so the two machines rarely change the same file. The
ones it updates in place can clash, such as `scorecard.json`, `reports/car-file.md` and `runs/answers.toml`. Then
`autodiag-sync` says "changed the same file", puts things back as they were and stops. It stops the same way on every
run until you fix it, but nothing is lost: new drives still commit on that machine. On the Pi you notice because
new drives stop showing up on the Mac; `journalctl --user -u autodiag-sync.service` says why.

On the machine that stopped:

```sh
cd ~/autodiag
git pull --rebase --autostash
git status
```

`git status` lists the clashing file under "both modified" (or "deleted by us" or "deleted by them" when one side
deleted it). For each one, pick a copy:

- keep this machine's: `git checkout --theirs <file>` (during a rebase, "theirs" is your own commit);
- keep the other machine's: `git checkout --ours <file>`;
- keep a deletion: `git rm <file>` instead of `git add <file>` below;
- or edit the file and remove the `<<<<<<<`, `=======` and `>>>>>>>` lines. For `reports/car-file.md`, take either
  copy and run `autodiag report` afterwards.

Then:

```sh
git add <file>
git -c core.editor=true rebase --continue
autodiag-sync
```

If `git status` still shows a rebase in progress, an older commit clashed too: pick a copy for each file again and
repeat. `git rebase --abort` puts everything back if you want to stop halfway. Never `git push --force`: it would
remove the other machine's files from the repo.

The Pi runs on car power, so a cut in the middle of a sync can leave git half done. If every run then fails with
`index.lock': File exists`, check that no git is running (`pgrep git`) and delete `~/autodiag/.git/index.lock`. If
`git status` shows a rebase in progress with no clashing file, run `git rebase --abort`.

### Starting over

If `autodiag-sync` says the repo and origin share no history, origin now points at a different repo. Nothing was
changed on either side. Check `git remote -v`. If it is wrong, put it back with `git remote set-url origin <url>`. To join a
repo that already has data, clone it to a new folder, copy your files in, and use that folder as the data home.
Moving to a new, empty repo needs none of this: set origin to it and the next run pushes everything there.

## Moving from car-diag's Pi scripts

| car-diag | autodiag |
| --- | --- |
| `pi/autostart.sh install`, `uninstall`, `status` | `autodiag pi install`, `uninstall`, `status` |
| `pi/autodrive.sh install <car>` | `autodiag pi install` (one install sets up both services; it takes no car) |
| `pi/autostart.sh run` | `autodiag pi boot` (the agent service runs it) |
| `pi/autostart.sh update main` | `autodiag pi update` |
| `pi/power.sh off`, `reboot` | `autodiag pi off`, `reboot` |
| `pi/power.sh setup`, `remove` | `autodiag pi power-setup`, `power-remove` |
| update mode `main` (`git pull` at boot) | `[pi] update = true` (see [Updates](#updates)) |
| `CAR_DIAG_UPDATE=main` / `off` | `AUTODIAG_PI_UPDATE=on` / `off` |
| `CAR_DIAG_NO_PULL=1` | `AUTODIAG_PI_UPDATE=off` |
| `CAR_DIAG_RC_NAME` | the name inside `[agent] pi_command` |
| tmux session `car` | tmux session `autodiag` |
| `car-diag-claude.service`, `car-diag-autodrive.service` | `autodiag-agent.service`, `autodiag-drive.service` |

The old services can stay installed but disabled while you try the new ones: `systemctl --user disable --now
car-diag-autodrive.service car-diag-claude.service`. Going back is the reverse: disable the autodiag services and
enable the old ones.
