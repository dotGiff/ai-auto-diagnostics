"""Harness-word check. Planted words are built at runtime so this file reads the same to the check."""

from pathlib import Path

import pytest

import check_harness_words as chw
from conftest import REPO_ROOT

CLAUDE_MD = "CLAUDE" + ".md"


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    write(tmp_path, "skills/scan/SKILL.md", "---\nname: scan\n---\nRun `autodiag scan`. See AGENTS.md.\n")
    write(tmp_path, "src/autodiag/templates/AGENTS.md", "# Data home\nGround rules.\n")
    return tmp_path


def test_clean_tree_passes(tree, capsys):
    assert chw.main(["--root", str(tree)]) == 0
    assert "OK, 2 file(s)" in capsys.readouterr().out


def test_empty_repo_passes(tmp_path):
    assert chw.main(["--root", str(tmp_path)]) == 0


def test_planted_claude_md_in_skill_fails(tree, capsys):
    write(tree, "skills/scan/reference.md", f"Write notes to {CLAUDE_MD}.\n")
    assert chw.main(["--root", str(tree)]) == 1
    assert f"skills/scan/reference.md:1: {CLAUDE_MD}" in capsys.readouterr().out


def test_planted_claude_md_in_agents_template_fails(tree):
    write(tree, "src/autodiag/templates/AGENTS.md", f"# Data home\nAlso read {CLAUDE_MD.lower()}.\n")
    assert chw.main(["--root", str(tree)]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "Settings live in ~/" + ".claude/settings.json.",
        "Publish it as a Claude " + "Doc.",
        "Use the Todo" + "Write tool.",
        "Ask with Ask" + "UserQuestion.",
    ],
)
def test_other_harness_words_fail(tree, text):
    write(tree, "skills/scan/SKILL.md", text + "\n")
    assert chw.main(["--root", str(tree)]) == 1


@pytest.mark.parametrize(
    "rel", ["src/autodiag/templates/" + CLAUDE_MD, ".claude-plugin/plugin.json", "README.md", "src/x.py"]
)
def test_exempt_and_uncovered_paths_pass(tree, rel):
    write(tree, rel, f"See {CLAUDE_MD} and ~/" + ".claude/.\n")
    assert chw.main(["--root", str(tree)]) == 0


def test_plugin_folder_name_is_not_a_dot_claude_path(tree):
    write(tree, "skills/scan/SKILL.md", "The " + ".claude-plugin/ folder wraps this skill.\n")
    assert chw.main(["--root", str(tree)]) == 0


def test_this_repo_is_clean(capsys):
    assert chw.main(["--root", str(REPO_ROOT)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        "Look in ~/" + ".claude for settings.",
        "CLAUDE" + ".local.md holds it.",
        "${CLAUDE_" + "PLUGIN_ROOT}/bin",
        "Spawn with subagent" + "_type set.",
        "Use Tool" + "Search first.",
    ],
)
def test_near_miss_harness_words_fail(tree, text):
    write(tree, "skills/scan/SKILL.md", text + "\n")
    assert chw.main(["--root", str(tree)]) == 1
