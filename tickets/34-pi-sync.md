---
id: 34
title: Get drive logs from the Pi to the Mac (owner's setup)
release: 0.2
status: built, qa fixes in 2026-12-15; owner sets up the private repo and runs it on the Pi
depends_on: 33
---
## Why
0.2 slice 3. autodiag has no sync code. The owner picks and sets up one (design open question 1).

## Scope
- Owner picked a private git repo (2026-12-15). autodiag still has no sync code: this is a setup guide only.
- docs/raspberry-pi.md gets a "Sync your data with a private git repo" section:
  - make the data home (`~/autodiag`) a git repo with a private remote; never the public code repo;
  - on the Pi, a deploy key with write access to that one repo only;
  - a systemd user timer (or a hook after `drive stop`) that commits and pushes new files; pull first, never force;
  - the Mac pulls (by hand or a launchd job), and what to do on a merge conflict;
  - a .gitignore for large or rebuildable files (raw audio after transcription, caches); say what is left out.
- Example names and paths are made up. No personal data in the doc.

## Done when
A drive log written on the Pi shows up on the Mac after a pull. The steps are checked against two local repos and a
bare remote in a temp folder (no GitHub, no real data).
