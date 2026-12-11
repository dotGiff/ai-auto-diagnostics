# ai-auto-diagnostics

Read-only OBD-II car diagnostics from the command line. Install name `ai-auto-diagnostics`, command `autodiag`.

Pre-release: nothing to use yet. MIT licensed.

## Skills
`skills/` holds the agent skills (open Agent Skills format): when and why to run each test, when to stop, and when
a car needs a shop. They are installed with the package; `autodiag commands` prints where.

In Claude Code, add them as a plugin:

```
/plugin marketplace add dotGiff/ai-auto-diagnostics
/plugin install autodiag@ai-auto-diagnostics
```

Any other agent: run `autodiag init`, start the agent in the data home it made, and point it at the skills folder.
