"""`autodiag init`: creates the data home, refuses a code checkout, safe to run again."""

import json
from pathlib import Path

from autodiag import home
from autodiag.cli import main
from autodiag.contract import ExitCode

EXPECTED = {".autodiag-format", "config.toml", "AGENTS.md", "CLAUDE.md"}


def run_json(capsys, *argv):
    code = main(["init", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_creates_the_data_home(temp_home, capsys):
    code, out = run_json(capsys)
    assert code == 0
    assert out["home"] == str(temp_home)
    assert out["already_set_up"] is False
    assert out["env_line"] is None
    assert {Path(p).name for p in out["files"]} == EXPECTED
    assert home.format_path(temp_home).read_text() == f"{home.FORMAT_VERSION}\n"
    assert home.vehicles_dir(temp_home).is_dir()
    assert home.listings_dir(temp_home).is_dir()
    assert home.require_home(write=True) == temp_home


def test_agents_md_is_short_and_claude_md_is_one_line(temp_home, capsys):
    run_json(capsys)
    assert len((temp_home / "AGENTS.md").read_text().splitlines()) < 60
    assert len((temp_home / "CLAUDE.md").read_text().splitlines()) == 1
    assert "AGENTS.md" in (temp_home / "CLAUDE.md").read_text()


def test_prints_plugin_install_lines(temp_home, capsys):
    assert main(["init"]) == 0
    out = capsys.readouterr().out
    assert "/plugin marketplace add" in out
    assert "/plugin install" in out
    assert "AGENTS.md" in out


def test_second_run_changes_nothing(temp_home, capsys):
    run_json(capsys)
    agents = temp_home / "AGENTS.md"
    agents.write_text("the owner's own notes\n")
    before = {p: p.read_bytes() for p in temp_home.rglob("*") if p.is_file()}
    code, out = run_json(capsys)
    assert code == 0
    assert out["already_set_up"] is True
    assert out["files"] == []
    assert {p: p.read_bytes() for p in temp_home.rglob("*") if p.is_file()} == before


def test_fills_in_a_missing_file(data_home, capsys):
    (data_home / "AGENTS.md").unlink()
    code, out = run_json(capsys)
    assert code == 0
    assert [Path(p).name for p in out["files"]] == ["AGENTS.md"]


def test_refuses_a_code_checkout(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text("")
    code, out = run_json(capsys, str(tmp_path))
    assert code == ExitCode.DATA
    assert out["error"] == "code_checkout"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pyproject.toml"]


def test_refuses_a_checkout_named_by_env(tmp_path, monkeypatch, capsys):
    (tmp_path / "pyproject.toml").write_text("")
    monkeypatch.setenv("AUTODIAG_HOME", str(tmp_path))
    code, out = run_json(capsys)
    assert out["error"] == "code_checkout"


def test_refuses_its_own_source_checkout(capsys):
    repo = Path(__file__).resolve().parents[1]
    code, out = run_json(capsys, str(repo / "data"))
    assert code == ExitCode.DATA
    assert out["error"] == "code_checkout"
    assert not (repo / "data").exists()


def test_refuses_a_file(tmp_path, capsys):
    target = tmp_path / "file"
    target.write_text("")
    code, out = run_json(capsys, str(target))
    assert code == ExitCode.DATA
    assert out["error"] == "home_not_a_folder"


def test_refuses_a_newer_format(data_home, capsys):
    home.format_path(data_home).write_text("99\n")
    code, out = run_json(capsys)
    assert code == ExitCode.DATA
    assert out["error"] == "format_too_new"


def test_other_path_prints_the_env_line(tmp_path, capsys):
    target = tmp_path / "elsewhere"
    code, out = run_json(capsys, str(target))
    assert code == 0
    assert out["env_line"] == f"export AUTODIAG_HOME={target}"
    assert (target / ".autodiag-format").exists()


def test_tilde_path_is_expanded(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    code, out = run_json(capsys, "~/data")
    assert code == 0
    assert out["home"] == str(tmp_path / "data")


def test_creates_missing_parents(tmp_path, capsys):
    target = tmp_path / "a" / "b" / "autodiag"
    assert run_json(capsys, str(target))[0] == 0
    assert target.is_dir()


def test_refuses_a_folder_inside_a_checkout(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text("")
    code, out = run_json(capsys, str(tmp_path / "data" / "autodiag"))
    assert out["error"] == "code_checkout"
    assert not (tmp_path / "data").exists()


def test_recreated_folder_counts_as_a_change(data_home, capsys):
    home.listings_dir(data_home).rmdir()
    code, out = run_json(capsys)
    assert out["already_set_up"] is False
    assert out["files"] == []
    assert home.listings_dir(data_home).is_dir()


def test_env_line_quotes_odd_paths(tmp_path, capsys):
    target = tmp_path / "a b$c"
    code, out = run_json(capsys, str(target))
    assert out["env_line"] == f"export AUTODIAG_HOME='{target}'"


def test_says_where_the_skills_are(temp_home, capsys):
    code, out = run_json(capsys)
    assert code == 0
    assert (Path(out["skills_dir"]) / "check-engine" / "SKILL.md").is_file()
    assert any("autodiag commands" in line for line in out["plugin_install"])
