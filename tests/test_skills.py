"""The skills in skills/: frontmatter, commands they name, read-only wording, the plugin manifests, the templates."""

import json
import re
from pathlib import Path

import pytest

import check_harness_words as chw
from autodiag import __version__, registry
from autodiag import skill_files as skill_files_mod
from autodiag.commands.init import PLUGIN_INSTALL
from conftest import REPO_ROOT

SKILLS = REPO_ROOT / "skills"
TEMPLATES = REPO_ROOT / "src" / "autodiag" / "templates"
PLUGIN = REPO_ROOT / ".claude-plugin"
EXPECTED = {
    "car-grade",
    "car-intake",
    "catalyst",
    "charging",
    "check-engine",
    "cold-start",
    "cooling",
    "evap-leak",
    "fix-check",
    "lean-vacuum",
    "misfire",
    "parts",
    "test-drive",
}
FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)
COMMAND_RE = re.compile(r"`autodiag ([a-z][a-z0-9-]*)")
FLAG_RE = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")
# --for owner: clear-check words its verdict for a buyer by default; the owner wording must be asked for (qa, slice 9)
ALLOWED_FLAGS = {"--help", "--json", "--for"}
# wording a read-only skill must not use: unknown is never "none", and the agent never clears or writes to the car
BANNED = (
    re.compile(r"none found", re.I),
    re.compile(r"\bno codes? found\b", re.I),
    re.compile(r"\bobd_tool\b|\./diag\b|\bdiag\.cmd\b"),
)


def skill_dirs():
    return sorted(p for p in SKILLS.iterdir() if p.is_dir())


def skill_files():
    return sorted(SKILLS.rglob("*.md"))


def frontmatter(path):
    match = FRONT_RE.match(path.read_text(encoding="utf-8"))
    assert match, f"{path}: no frontmatter"
    fields = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def test_every_old_skill_is_ported():
    assert {p.name for p in skill_dirs()} == EXPECTED


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_frontmatter_names_the_folder_and_says_when(name):
    fields = frontmatter(SKILLS / name / "SKILL.md")
    assert set(fields) == {"name", "description"}
    assert fields["name"] == name
    assert 0 < len(fields["description"]) <= 1024
    assert "Use " in fields["description"]


def test_every_command_a_skill_names_exists():
    known = set(registry.all_commands())
    missing = {
        f"{path.relative_to(SKILLS)}: autodiag {cmd}"
        for path in skill_files()
        for cmd in COMMAND_RE.findall(path.read_text(encoding="utf-8"))
        if cmd not in known
    }
    assert not missing


def test_skills_never_restate_flags():
    found = {
        f"{path.relative_to(SKILLS)}: {flag}"
        for path in skill_files()
        for flag in FLAG_RE.findall(path.read_text(encoding="utf-8"))
        if flag not in ALLOWED_FLAGS
    }
    assert not found


def test_no_unknown_as_none_or_old_script_names():
    hits = [
        f"{path.relative_to(SKILLS)}: {rx.pattern}"
        for path in skill_files()
        for rx in BANNED
        if rx.search(path.read_text(encoding="utf-8"))
    ]
    assert not hits


def test_clearing_is_always_the_owners_call():
    for path in skill_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if "`autodiag clear`" in line:
                near = " ".join(lines[max(0, i - 1) : i + 1])  # the sentence often wraps onto this line
                assert re.search(r"owner|\bthey run\b|\bthem run\b", near), f"{path.relative_to(SKILLS)}: {line}"


def test_harness_word_check_passes_on_the_repo(capsys):
    assert chw.main(["--root", str(REPO_ROOT)]) == 0


def test_templates_are_short_and_name_the_skills():
    agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
    assert len(agents.splitlines()) < 60
    assert "skills_dir" in agents
    claude = (TEMPLATES / "CLAUDE.md").read_text(encoding="utf-8")
    assert len(claude.splitlines()) == 1
    assert "AGENTS.md" in claude


def test_plugin_manifests_match_the_install_lines_init_prints():
    plugin = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
    market = json.loads((PLUGIN / "marketplace.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "autodiag"
    assert plugin["license"] == "MIT"
    assert market["name"] == "ai-auto-diagnostics"
    assert [p["name"] for p in market["plugins"]] == ["autodiag"]
    assert market["plugins"][0]["source"] == "./"
    joined = "\n".join(PLUGIN_INSTALL)
    assert f"marketplace add dotGiff/{market['name']}" in joined
    assert f"install {plugin['name']}@{market['name']}" in joined
    assert "version" not in plugin or plugin["version"].startswith(__version__.split(".dev")[0])


def test_commands_prints_the_skills_folder(capsys):
    from autodiag.cli import main

    assert main(["commands", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (Path(out["skills_dir"]) / "check-engine" / "SKILL.md").is_file()


def test_the_wheel_ships_the_skills():
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"skills" = "autodiag/skills"' in pyproject
    assert skill_files_mod.PACKAGED.parts[-2:] == ("autodiag", "skills")


def test_the_saved_next_step_block_is_kept_once():
    """Audit C-5: the 'Saved next step' rules live in skills/next-step.md only; every skill points there."""
    shared = (SKILLS / "next-step.md").read_text(encoding="utf-8")
    rule = "how old it is (`stale`: over 30 days, may be out of date)"
    assert rule in shared
    copies = [p for p in skill_files() if rule in p.read_text(encoding="utf-8")]
    assert copies == [SKILLS / "next-step.md"]
    for d in skill_dirs():
        assert "`next-step.md`" in (d / "SKILL.md").read_text(encoding="utf-8"), d.name
