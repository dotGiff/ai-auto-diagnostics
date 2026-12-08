#!/usr/bin/env python3
"""Harness-word check: fail if harness-neutral files name one harness.

Covered: everything under `skills/`, and the `AGENTS.md` template `autodiag init` writes.
Exempt: `.claude-plugin/` and the `CLAUDE.md` template (they exist for that harness).

Stdlib only, so CI can run it before installing anything.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

COVERED_DIRS = ("skills",)
TEMPLATES = "src/autodiag/templates/"
COVERED_FILES = (TEMPLATES + "AGENTS.md",)
EXEMPT = (".claude-plugin/", TEMPLATES + "CLAUDE.md")

# Tool names that only exist in Claude Code.
CLAUDE_ONLY_TOOLS = (
    "AskUserQuestion",
    "SendMessage",
    "ToolSearch",
    "BashOutput",
    "EnterPlanMode",
    "ExitPlanMode",
    "KillShell",
    "MultiEdit",
    "NotebookEdit",
    "SlashCommand",
    "TodoWrite",
    "WebFetch",
    "WebSearch",
)

RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CLAUDE.md", re.compile(r"(?i)\bclaude(?:\.local)?\.md\b")),
    (".claude/ path", re.compile(r"(?i)(?<![\w-])\.claude(?![\w.-])")),
    ("Claude plugin variable", re.compile(r"\bCLAUDE_PLUGIN_ROOT\b|\bsubagent_type\b")),
    ("Claude Doc", re.compile(r"(?i)\bclaude\s+docs?\b")),
    ("Claude-only tool name", re.compile(r"\b(?:" + "|".join(CLAUDE_ONLY_TOOLS) + r")\b")),
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    text: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.text}"


def covered_files(root: Path) -> Iterator[Path]:
    for d in COVERED_DIRS:
        base = root / d
        if base.is_dir():
            yield from sorted(p for p in base.rglob("*") if p.is_file())
    for f in COVERED_FILES:
        p = root / f
        if p.is_file():
            yield p


def is_exempt(rel: str) -> bool:
    return any(rel == e or rel.startswith(e) for e in EXEMPT)


def scan_text(text: str, rel: str) -> list[Finding]:
    findings = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for name, pattern in RULES:
            m = pattern.search(line)
            if m:
                findings.append(Finding(rel, lineno, name, m.group(0)))
    return findings


def run(root: Path) -> tuple[int, list[Finding]]:
    count = 0
    findings: list[Finding] = []
    for path in covered_files(root):
        rel = path.relative_to(root).as_posix()
        if is_exempt(rel):
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        count += 1
        findings.extend(scan_text(data.decode("utf-8", errors="replace"), rel))
    return count, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (default: cwd)")
    args = parser.parse_args(argv)
    count, findings = run(args.root.resolve())
    for f in findings:
        print(f)
    if findings:
        print(f"harness-word check: FAIL, {len(findings)} finding(s) in {count} file(s).")
        print(
            "Fix: say 'the agent' or 'AGENTS.md', name an autodiag command, or move harness wording to "
            f"{TEMPLATES}CLAUDE.md or .claude-plugin/."
        )
        return 1
    print(f"harness-word check: OK, {count} file(s) scanned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
