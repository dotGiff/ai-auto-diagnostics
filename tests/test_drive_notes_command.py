"""Ticket 32: `autodiag drive notes ...` through the CLI, and the voice notes `drive stop` makes from the cabin
recording. A made-up car, made-up remarks and a made-up drive log in a temp data home. The speech model is faked
(notes.speech), so these never need the voice extra, ffmpeg, audio or a microphone."""

import json
import sys

import pytest

from autodiag.cli import main
from autodiag.drive import control
from autodiag.drive import notes as dn
from autodiag.purchase import scorecard

# (seconds into the recording, made-up words)
SPEECH = [(60.0, "Brakes. They're grinding."), (120.0, "Hard brake. It stopped."), (240.0, "AC works great")]


@pytest.fixture
def car(data_home, capsys):
    assert main(["car", "new", "demo-car", "--year", "2001", "--make", "Testmake", "--model", "Demo"]) == 0
    capsys.readouterr()
    vdir = data_home / "vehicles" / "demo-car"
    (vdir / "logs").mkdir(exist_ok=True)
    with open(vdir / "logs" / "2099-01-01_test_drive_1000.csv", "w", encoding="utf-8") as f:
        f.write("t_s,wall,rpm,speed_kph,throttle_pct\n")
        for i in range(300):
            f.write(f"{i}.0,{dn.s_to_hms(36000 + i)},750,0.0,15\n")
    sc = {"vehicle": {}, "listing": {}, "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS]}
    for c in sc["checks"]:
        if c["id"] in ("brakes", "electrics_ac"):
            c["status"], c["value"], c["detail"] = "pending", None, ""
    (vdir / "scorecard.json").write_text(json.dumps(sc), encoding="utf-8")
    (vdir / "memo.m4a").write_bytes(b"made-up audio, never decoded")
    return vdir


@pytest.fixture
def speech(monkeypatch):
    calls = []

    def fake(audio, model="small.en", voice=None):
        calls.append((str(audio), model))
        return [(a, a + 2, text) for a, text in SPEECH], 300.0

    monkeypatch.setattr(dn, "speech", fake)
    monkeypatch.setattr(dn, "load_voice", lambda: None)
    return calls


def run(capsys, *argv):
    code = main(["drive", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_run_pending_decide_through_the_cli(car, speech, capsys):
    memo = str(car / "memo.m4a")
    code, out = run(
        capsys, "notes", "run", memo, "--start", "10:00:00", "--apply", "--align", "none", "--vehicle", "demo-car"
    )
    assert code == 0, out
    d = out["details"]
    assert d["sub"] == "run" and d["applied"] is True
    assert [r["wall"] for r in d["remarks"]] == ["10:01:00", "10:02:00", "10:04:00"]
    assert all(r["in_log"] for r in d["remarks"])
    notes_csv = car / "logs" / f"{d['notes'].rsplit('/', 1)[-1]}"
    assert notes_csv.exists() and d["notes"] in out["files"]
    assert str(car / "scorecard.json") in out["files"]
    assert any(f.endswith("_drive-notes.md") for f in out["files"])
    assert any(f.endswith("_annotated.csv") for f in out["files"])
    assert speech == [(memo, dn.default_model())]

    code, out = run(capsys, "notes", "pending", "--vehicle", "demo-car")
    assert code == 0 and len(out["details"]["remarks"]) == 3
    ac = next(r for r in out["details"]["pending"] if r["check"] == "electrics_ac")
    assert ac["command"].startswith("autodiag drive notes decide --vehicle demo-car --at 10:04:00")
    assert out["files"] == []

    code, out = run(
        capsys,
        "notes",
        "decide",
        "--vehicle",
        "demo-car",
        "--at",
        "10:01:00",
        "--check",
        "brakes",
        "--as",
        "warn",
        "--quote",
        "grinding",
        "--reason",
        "they = the brakes",
    )
    assert code == 0, out
    assert out["details"]["decision"]["as"] == "warn" and out["details"]["decision"]["by"] == "agent"
    assert str(car / "scorecard.json") in out["files"]
    ch = scorecard.check_map(scorecard.load(car))["brakes"]
    assert (ch["status"], ch["value"]) == ("warn", "driver noticed")

    code, out = run(
        capsys,
        "notes",
        "decide",
        "--vehicle",
        "demo-car",
        "--at",
        "10:01:00",
        "--check",
        "brakes",
        "--as",
        "warn",
        "--quote",
        "squealing",
    )
    assert (code, out["error"]) == (2, "quote_not_found") and "Brakes. They're grinding." in out["fix"]


def test_transcribe_writes_the_remarks(car, speech, capsys, tmp_path):
    out_csv = tmp_path / "n.csv"
    code, out = run(
        capsys,
        "notes",
        "transcribe",
        str(car / "memo.m4a"),
        "--out",
        str(out_csv),
        "--start",
        "10:00:00",
        "--model",
        "base.en",
    )
    assert code == 0, out
    assert out["files"] == [str(out_csv)] and speech[-1][1] == "base.en"
    assert "10:01:00,60.0,62.0,Brakes. They're grinding." in out_csv.read_text()


def test_without_the_voice_extra_the_error_names_the_install(car, capsys, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # import fails as if not installed
    code, out = run(
        capsys, "notes", "transcribe", str(car / "memo.m4a"), "--out", str(tmp_path / "n.csv"), "--start", "10:00:00"
    )
    assert (code, out["error"]) == (2, "voice_missing")
    assert "pip install 'ai-auto-diagnostics[voice]'" in out["fix"]
    assert not (tmp_path / "n.csv").exists()


def test_analyze_pending_decide_need_no_voice_extra(car, capsys, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    notes_csv = tmp_path / "n.csv"
    notes_csv.write_text("wall,text,label,checks,polarity,kind\n10:02:00,AC works great,,,ok,remark\n")
    code, out = run(capsys, "notes", "analyze", "--notes", str(notes_csv), "--apply", "--vehicle", "demo-car")
    assert code == 0, out
    code, out = run(capsys, "notes", "pending", "--vehicle", "demo-car")
    assert code == 0 and out["details"]["pending"][0]["check"] == "electrics_ac"


@pytest.mark.parametrize(
    "argv, error",
    [
        (("notes",), "bad_usage"),
        (("notes", "listen"), "bad_usage"),
        (("notes", "run"), "bad_usage"),
        (("notes", "pending", "extra"), "bad_usage"),
        (("notes", "transcribe", "a.m4a"), "bad_usage"),  # no --out
        (("notes", "decide", "--at", "10:00:00"), "bad_usage"),  # no --check/--as/--quote
        (("notes", "pending", "--at", "10:00:00"), "bad_flag"),
        (("notes", "pending", "--hours", "2"), "bad_flag"),
        (("start", "--apply"), "bad_flag"),
        (("status", "--no-notes"), "bad_flag"),
        (("stop", "--quote", "x"), "bad_flag"),
        (("auto", "status", "--model", "base.en"), "bad_flag"),
    ],
)
def test_bad_usage_names_the_fix(car, capsys, argv, error):
    code, out = run(capsys, *argv, "--vehicle", "demo-car")
    assert (code, out["error"]) == (2, error), out
    assert out["fix"]


def test_a_decide_with_no_notes_names_the_step_before(car, capsys):
    code, out = run(
        capsys,
        "notes",
        "decide",
        "--vehicle",
        "demo-car",
        "--at",
        "10:01:00",
        "--check",
        "brakes",
        "--as",
        "ok",
        "--quote",
        "x",
    )
    assert (code, out["error"]) == (4, "no_drive_notes") and "drive notes run" in out["fix"]


def stopped(car, memo=True, rows=300):
    return {
        "started": "2099-01-01 10:00:00",
        "stopped_at": "2099-01-01 10:05:00",
        "processes": {},
        "log": str(car / "logs" / "2099-01-01_test_drive_1000.csv"),
        "rows": rows,
        **({"memo": str(car / "memo.m4a"), "recording_started": "10:00:00"} if memo else {}),
    }


def test_stop_transcribes_the_cabin_recording(car, speech, capsys, monkeypatch):
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--apply", "--model", "tiny.en", "--vehicle", "demo-car")
    assert code == 0, out
    n = out["details"]["notes"]
    assert n["status"] == "done" and n["applied"] is True
    assert speech == [(str(car / "memo.m4a"), "tiny.en")]
    assert n["notes"] in out["files"] and str(car / "scorecard.json") in out["files"]
    assert len(scorecard.load(car)["drive"]["notes"]) == 3
    # the recording's own start time lines the remarks up: no --start needed
    assert "10:01:00" in json.dumps(scorecard.load(car)["drive"]["notes"])


def test_stop_without_apply_leaves_the_scorecard(car, speech, capsys, monkeypatch):
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    assert code == 0 and out["details"]["notes"]["status"] == "done"
    assert "drive" not in scorecard.load(car)


def test_stop_no_notes_and_no_recording(car, speech, capsys, monkeypatch):
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--no-notes", "--vehicle", "demo-car")
    assert code == 0 and out["details"]["notes"] == {"status": "skipped"} and speech == []
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car, memo=False))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    assert code == 0 and "notes" not in out["details"] and speech == []
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car, rows=0))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    assert code == 0 and out["details"]["notes"] == {"status": "no_log"} and speech == []


def test_stop_without_the_voice_extra_still_stops(car, capsys, monkeypatch):
    """The drive is stopped either way; the notes that couldn't be made say how to fix it."""
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    assert code == 0, out
    n = out["details"]["notes"]
    assert (n["status"], n["error"]) == ("failed", "voice_missing") and "[voice]" in n["fix"]


def test_audio_ffmpeg_cannot_read_names_the_fix(car, capsys, monkeypatch, tmp_path):
    """A recording ffmpeg can't decode (cut short by a power loss) is a data error naming the fix, not a crash."""
    import subprocess
    import types

    fw = types.ModuleType("faster_whisper")
    fw.WhisperModel = lambda *a, **k: object()
    vad = types.ModuleType("faster_whisper.vad")
    vad.VadOptions = vad.get_speech_timestamps = None
    monkeypatch.setitem(sys.modules, "faster_whisper", fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    monkeypatch.setitem(sys.modules, "numpy", types.ModuleType("numpy"))
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"made-up: Invalid data found")
    )
    code, out = run(capsys, "notes", "transcribe", str(car / "memo.m4a"), "--out", str(tmp_path / "n.csv"))
    assert (code, out["error"]) == (4, "audio_unreadable") and "Invalid data" in out["cause"]


def test_stop_survives_an_unexpected_notes_failure(car, capsys, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("made-up failure")

    monkeypatch.setattr(dn, "run", boom)
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    assert code == 0, out
    n = out["details"]["notes"]
    assert (n["status"], n["error"]) == ("failed", "internal") and "drive notes run" in n["fix"]
    assert out["details"]["rows"] == 300  # the stop's own result is kept


def test_run_that_fails_after_transcribing_says_the_remarks_were_kept(car, speech, capsys):
    code, out = run(capsys, "notes", "run", str(car / "memo.m4a"), "--log", "logs/nope.csv", "--vehicle", "demo-car")
    assert (code, out["error"]) == (4, "no_drive_log")
    assert "_notes.csv" in out["fix"] and "drive notes analyze --notes" in out["fix"]


def test_vehicle_where_it_means_nothing_is_refused(car, capsys, tmp_path):
    for argv in (("auto", "settings"), ("notes", "transcribe", "a.m4a", "--out", str(tmp_path / "n.csv"))):
        code, out = run(capsys, *argv, "--vehicle", "demo-car")
        assert (code, out["error"]) == (2, "bad_flag"), argv


def test_the_transcript_is_never_taken_for_the_drive_log(car, tmp_path):
    notes_csv = car / "logs" / "2099-01-01_test_drive_1000_memo_notes.csv"
    notes_csv.write_text("wall,text,label,checks,polarity,kind\n10:02:00,AC works great,,,ok,remark\n")
    assert dn.newest(car / "logs", "*test_drive*.csv").name == "2099-01-01_test_drive_1000.csv"


def test_applied_is_false_when_there_is_no_scorecard(car, capsys, tmp_path):
    (car / "scorecard.json").unlink()
    notes_csv = tmp_path / "n.csv"
    notes_csv.write_text("wall,text,label,checks,polarity,kind\n10:02:00,AC works great,,,ok,remark\n")
    code, out = run(capsys, "notes", "analyze", "--notes", str(notes_csv), "--apply", "--vehicle", "demo-car")
    assert code == 0 and out["details"]["applied"] is False


def test_a_corrupt_scorecard_names_the_fix(car, capsys, tmp_path):
    (car / "scorecard.json").write_text("{")
    notes_csv = tmp_path / "n.csv"
    notes_csv.write_text("wall,text,label,checks,polarity,kind\n10:02:00,AC works great,,,ok,remark\n")
    code, out = run(capsys, "notes", "analyze", "--notes", str(notes_csv), "--vehicle", "demo-car")
    assert (code, out["error"]) == (4, "bad_scorecard")


def test_stop_flags_that_would_do_nothing(car, speech, capsys, monkeypatch):
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--no-notes", "--apply", "--vehicle", "demo-car")
    assert (code, out["error"]) == (2, "bad_flag")
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car, memo=False))
    code, out = run(capsys, "stop", "--apply", "--vehicle", "demo-car")
    assert code == 0 and out["details"]["notes"] == {"status": "no_recording"} and speech == []


def test_unexpected_failure_hint_keeps_the_log_and_start(car, capsys, monkeypatch):
    monkeypatch.setattr(dn, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("made-up")))
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    fix = out["details"]["notes"]["fix"]
    assert "--log " + str(car / "logs" / "2099-01-01_test_drive_1000.csv") in fix and "--start 10:00:00" in fix


def test_stop_that_transcribed_then_failed_points_at_the_kept_remarks(car, speech, capsys, monkeypatch):
    def refuse(*a, **k):
        raise dn.DataError("no_drive_log", "made-up refusal.", "Pass --log.")

    monkeypatch.setattr(dn, "analyze", refuse)
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--vehicle", "demo-car")
    n = out["details"]["notes"]
    assert code == 0 and (n["status"], n["error"]) == ("failed", "no_drive_log")
    assert n["notes"].endswith("memo_notes.csv") and n["notes"] in out["files"]
    assert f"drive notes analyze --notes {n['notes']}" in n["fix"]


def test_wrong_sub_flag_names_the_sub(car, capsys):
    code, out = run(capsys, "notes", "analyze", "--notes", "n.csv", "--model", "base.en", "--vehicle", "demo-car")
    assert (code, out["error"]) == (2, "bad_flag") and "not `drive notes analyze`" in out["cause"]


def test_voice_missing_prints_nothing_first(car, capsys, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    code = main(["drive", "notes", "transcribe", str(car / "memo.m4a"), "--out", str(tmp_path / "n.csv")])
    err = capsys.readouterr().err
    assert code == 2 and "voice extra" in err
    assert "Transcribing with" not in err and "metadata" not in err


def test_stop_voice_missing_names_the_notes_command(car, capsys, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setattr(control, "stop", lambda home, wrote=None: stopped(car))
    code, out = run(capsys, "stop", "--apply", "--vehicle", "demo-car")
    fix = out["details"]["notes"]["fix"]
    want = (
        f"autodiag drive notes run {car / 'memo.m4a'} --vehicle demo-car "
        f"--log {car / 'logs' / '2099-01-01_test_drive_1000.csv'} --start 10:00:00 --apply"
    )
    assert code == 0 and "pip install 'ai-auto-diagnostics[voice]'" in fix and want in fix
    assert "then retry" not in fix
