"""Personal-data check. Planted values are built at runtime so this file itself stays clean."""

import subprocess
from pathlib import Path

import pytest

import check_personal_data as cpd
from conftest import REPO_ROOT

# A made-up 17-character VIN, assembled so no full VIN appears in the source.
FAKE_VIN = "".join(["9ZY", "TEST", "0ABC", "123456"])
EMAIL = "someone" + "@" + "mailbox.test"


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    write(tmp_path, "README.md", "# demo\nNothing personal here.\n")
    write(tmp_path, "src/pkg/mod.py", "x = 1\n")
    return tmp_path


def test_fake_vin_shape():
    assert len(FAKE_VIN) == 17


def test_clean_tree_passes(tree, capsys):
    assert cpd.main(["--root", str(tree)]) == 0
    assert "OK" in capsys.readouterr().out


def test_planted_full_vin_fails(tree, capsys):
    write(tree, "examples/profile.md", f"VIN: {FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "examples/profile.md:1: full VIN" in out
    assert FAKE_VIN not in out, "the CI log must not repeat the VIN"
    assert FAKE_VIN[-6:] in out


def test_lowercase_vin_fails(tree):
    write(tree, "notes.txt", f"vin={FAKE_VIN.lower()}\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_last_six_only_passes(tree):
    write(tree, "examples/profile.md", f"VIN ends {FAKE_VIN[-6:]}\nMasked: {'X' * 11}{FAKE_VIN[-6:]}\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_allowlisted_fake_vin_passes(tree):
    write(tree, "tests/fixtures/scan.json", f'{{"vin": "{FAKE_VIN}"}}\n')
    write(tree, cpd.ALLOWLIST_PATH, f'vins = ["{FAKE_VIN}"]\n')
    assert cpd.main(["--root", str(tree)]) == 0


def test_tokens_that_are_not_vins_pass(tree):
    write(
        tree,
        "data.txt",
        "12345678901234567\n"  # digits only
        "abcdefghjklmnprst\n"  # letters only
        "0123456789abcdef0123456789abcdef01234567\n"  # a git sha, longer than 17
        "ABCDEFGH1234567890\n",  # 18 characters
    )
    assert cpd.main(["--root", str(tree)]) == 0


def test_personal_email_fails(tree, capsys):
    write(tree, "CONTRIBUTING.md", f"Mail {EMAIL} with questions.\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "email address" in out
    assert EMAIL not in out


def test_noreply_and_example_emails_pass(tree):
    noreply = "123+someone" + "@" + "users.noreply.github.com"
    example = "you" + "@" + "example.com"
    write(tree, "README.md", f"{noreply}\n{example}\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_latlong_pair_fails(tree):
    write(tree, "log.csv", "t,where\n1," + ", ".join(["40.12345", "-111.65432"]) + "\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_labelled_coordinate_fails(tree):
    write(tree, "drive.json", '{"lat' + 'itude": 40.1234}\n')
    assert cpd.main(["--root", str(tree)]) == 1


def test_sensor_pairs_with_few_decimals_pass(tree):
    write(tree, "log.csv", "rpm,maf_gps\n812,3.41\n815,3.4211\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_vin_inside_a_binary_file_fails(tree, capsys):
    (tree / "photo.bin").write_bytes(b"\0\1\2" + FAKE_VIN.encode() + b"\0\xff")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "photo.bin (binary)" in out
    assert FAKE_VIN not in out


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def init_repo(root: Path) -> None:
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test" + "@" + "example.com")
    git(root, "config", "commit.gpgsign", "false")


def test_git_tree_includes_untracked_but_not_ignored(tree):
    init_repo(tree)
    write(tree, ".gitignore", "secret/\n")
    write(tree, "secret/car.md", f"{FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 0
    write(tree, "new.md", f"{FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_history_catches_a_vin_removed_from_the_tree(tree, capsys):
    init_repo(tree)
    write(tree, "car.md", f"{FAKE_VIN}\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    write(tree, "car.md", "gone\n")
    git(tree, "commit", "-qam", "remove")
    assert cpd.main(["--root", str(tree)]) == 0
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "car.md@" in capsys.readouterr().out


def test_this_repo_is_clean(capsys):
    assert cpd.main(["--root", str(REPO_ROOT)]) == 0, capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        '{"coordinates": [' + ", ".join(["-111.65432", "40.12345"]) + "]}",  # GeoJSON, longitude first
        "<coordinates>" + ",".join(["-122.41942", "37.77493", "0"]) + "</coordinates>",  # KML
        "\t".join(["40.12345", "-111.65432"]),  # tab-separated
        '{"gps_lat": ' + "40.123456}",  # prefixed key
    ],
)
def test_other_coordinate_shapes_fail(tree, text):
    write(tree, "geo.txt", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_fuel_trim_and_float_noise_pass(tree):
    write(tree, "obd.csv", "stft,ltft\n0.78125,2.34375\n-3.90625,10.15625\n14.700000000000001,0.1\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_clone_url_and_image_names_pass(tree):
    write(tree, "README.md", "git clone " + "git" + "@github.com:owner/repo.git\n![logo](logo" + "@2x.png)\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_email_domain_is_masked(tree, capsys):
    write(tree, "a.md", "x" + "@" + "familyname.net\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "familyname" not in capsys.readouterr().out


def test_vin_in_a_file_name_fails(tree):
    write(tree, f"cars/{FAKE_VIN}.md", "notes\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_utf16_file_is_scanned(tree):
    (tree / "export.csv").write_bytes(f"vin\n{FAKE_VIN}\n".encode("utf-16"))
    assert cpd.main(["--root", str(tree)]) == 1


def test_history_scans_commit_metadata(tree, capsys):
    init_repo(tree)
    git(tree, "commit", "-q", "--allow-empty", "-m", f"add car {FAKE_VIN}")
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "commit metadata" in capsys.readouterr().out


def test_history_scans_author_email(tree):
    init_repo(tree)
    git(tree, "-c", "user.email=" + "real" + "@" + "mailbox.test", "commit", "-q", "--allow-empty", "-m", "x")
    assert cpd.main(["--root", str(tree), "--history"]) == 1


def test_history_scans_deleted_paths(tree):
    init_repo(tree)
    write(tree, f"{FAKE_VIN}.md", "x\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    git(tree, "rm", "-q", f"{FAKE_VIN}.md")
    git(tree, "commit", "-qm", "rm")
    assert cpd.main(["--root", str(tree), "--history"]) == 1


def test_empty_repo_history_passes(tree):
    init_repo(tree)
    assert cpd.main(["--root", str(tree), "--history"]) == 0


@pytest.mark.parametrize(
    "text",
    [
        ", ".join(["40.7128", "-74.0060"]),  # 4 places, written by hand
        "; ".join(["40.7128", "-74.0060"]),
        " ".join(["40.71280", "-74.00600"]),  # whitespace only
        "  ".join(["-74.00600", "40.71280"]),  # whitespace only, longitude first
        " ".join(["1.2345", "40.71280", "-74.00600"]),  # a skipped 4-place pair does not hide the next pair
    ],
)
def test_short_and_space_separated_pairs_fail(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_obd_float_columns_pass(tree):
    write(
        tree,
        "obd.csv",
        "maf,load\n3.4211,12.5432\n"  # 4 places, bare comma
        "3.4211 12.5432\n"  # 4 places, whitespace table
        + ", ".join(["0.015625", "81.6875", "97.296875"])  # OBDb scaled samples: binary fractions
        + "\n"
        + " ".join(["2.34375", "-10.15625"])  # fuel trims, whitespace
        + "\n",
    )
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize("local", ["noreply", "no-reply"])
def test_noreply_on_a_personal_domain_fails(tree, local):
    write(tree, "a.md", local + "@" + "gmail.com\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_github_noreply_passes(tree):
    write(tree, "a.md", "noreply" + "@" + "github.com\n")
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "split",
    [
        " ".join([FAKE_VIN[:5], FAKE_VIN[5:11], FAKE_VIN[11:]]),
        "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]),
        "VIN " + " ".join([FAKE_VIN[:3], FAKE_VIN[3:]]),
    ],
)
def test_split_vin_fails(tree, capsys, split):
    write(tree, "car.md", split + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "full VIN (split)" in out
    assert split not in out
    assert FAKE_VIN[-6:] in out


def test_allowlisted_split_vin_passes(tree):
    write(tree, "car.md", "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]) + "\n")
    write(tree, cpd.ALLOWLIST_PATH, f'vins = ["{FAKE_VIN}"]\n')
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "text",
    [
        "the module answered " + "J1979 0100 at once",  # prose next to codes
        "and permanent " + "P0455 stayed",
        "550e8400-e29b-41d4-a716-446655440000",  # UUID
        "2026-12-08 487722b 55277f5 665bc2a",  # date and short shas
        '<path d="M330 500M330 ' + '500L415 473.4L419.7 262"/>',  # SVG path data
    ],
)
def test_split_vin_lookalikes_pass(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "text",
    [
        "x-" + "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]),  # prefix joined by a hyphen
        "car-" + " ".join([FAKE_VIN[:5], FAKE_VIN[5:11], FAKE_VIN[11:]]),
        "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]) + "-v2",  # suffix joined by a hyphen
        "scan-" + "-".join([FAKE_VIN[:9], FAKE_VIN[9:]]) + "-2026.json",
    ],
)
def test_split_vin_inside_a_hyphenated_name_fails(tree, capsys, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "full VIN (split)" in capsys.readouterr().out


# Spelled-out emails. Pieces are joined at runtime so this file stays clean.
SPELLED = ["someone", "mailbox", "net"]


@pytest.mark.parametrize(
    "text",
    [
        "Mail {0} at {1} dot {2} with questions.",
        "{0} [at] {1} [dot] {2}",
        "{0}(at){1}(dot){2}",
        "{0} AT {1} DOT {2}",
        "{0} {{at}} {1} {{dot}} {2}",
        "{0} [at] {1}.{2}",  # bracketed at, literal dot
        "{0} at mail dot {1} dot {2}",  # more than one dot
        "{0} at gm" + "ail.com",  # plain at and dot, a personal mail provider
        "{0}  at  ICLOUD . COM",
    ],
)
def test_spelled_out_email_fails(tree, capsys, text):
    write(tree, "CONTRIBUTING.md", text.format(*SPELLED) + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "email address (spelled out)" in out
    assert "mailbox" not in out


@pytest.mark.parametrize(
    "text",
    [
        "Look at the dot com bubble.",
        "See the docs at docs.python.org for details.",
        "Logged at idle. Dot plots show the trims.",
        "The speed at idle dot plot is in the notes.",  # not a mail TLD
        "Start at 5 dot 30 on the dial.",
        "Write to you at example dot com.",  # allow-listed domain
        "Write to you [at] example [dot] org.",
        "the scan at noon, then the log at dusk",
        "Point at a dot and read the code.",
    ],
)
def test_at_and_dot_in_prose_pass(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_email_inside_a_binary_file_fails(tree):
    email = "someone" + "@" + "mailbox.net"  # binary runs need a mail TLD (see scan_text)
    (tree / "export.db").write_bytes(b"\0\0\x10" + email.encode() + b"\0\x01")
    assert cpd.main(["--root", str(tree)]) == 1


def test_utf16_run_inside_a_binary_file_fails(tree):
    (tree / "doc.bin").write_bytes(
        bytes(range(1, 256)) * 40 + b"\0" + f"vin {FAKE_VIN}".encode("utf-16-le") + b"\0\x01"
    )
    assert cpd.main(["--root", str(tree)]) == 1


def test_email_shaped_noise_in_a_binary_file_passes(tree):
    (tree / "blob.bin").write_bytes(b"\0\x01" + b"Qz" + b"@" + b"k9.jYw" + b"\0\x02")
    assert cpd.main(["--root", str(tree)]) == 0


def test_random_binary_passes(tree):
    import random

    (tree / "noise.bin").write_bytes(random.Random(0).randbytes(4_000_000))
    assert cpd.main(["--root", str(tree)]) == 0


def test_fixture_photos_pass(tmp_path):
    for photo in sorted((REPO_ROOT / "tests" / "fixtures" / "photo").glob("*.jpg")):
        (tmp_path / photo.name).write_bytes(photo.read_bytes())
    assert list(tmp_path.glob("*.jpg"))
    assert cpd.main(["--root", str(tmp_path)]) == 0


# EXIF GPS. Built at runtime from made-up values (12 deg 34 min 56 sec), never from a real place.


def _ifd(order: str, entries: list[tuple[int, int, int, bytes]], extra_at: int) -> tuple[bytes, bytes]:
    """One TIFF IFD: entries are (tag, type, count, value bytes). Values over 4 bytes go after the IFD."""
    import struct

    head = struct.pack(order + "H", len(entries))
    body = b""
    extra = b""
    base = extra_at + 2 + 12 * len(entries) + 4
    for tag, typ, count, value in entries:
        if len(value) <= 4:
            field = value.ljust(4, b"\0")
        else:
            field = struct.pack(order + "I", base + len(extra))
            extra += value
        body += struct.pack(order + "HHI", tag, typ, count) + field
    return head + body + struct.pack(order + "I", 0), extra


def _rationals(order: str, values: list[tuple[int, int]]) -> bytes:
    import struct

    return b"".join(struct.pack(order + "II", n, d) for n, d in values)


def exif_tiff(order: str = "<", lat=((12, 1), (34, 1), (56, 1)), lon=((65, 1), (43, 1), (21, 1)), gps=True) -> bytes:
    import struct

    mark = b"II*\0" if order == "<" else b"MM\0*"
    ifd0_at = 8
    if not gps:
        ifd0, extra0 = _ifd(order, [(0x0112, 3, 1, struct.pack(order + "H", 1))], ifd0_at)
        return mark + struct.pack(order + "I", ifd0_at) + ifd0 + extra0
    ifd0_size = 2 + 12 + 4
    gps_at = ifd0_at + ifd0_size
    ifd0, extra0 = _ifd(order, [(0x8825, 4, 1, struct.pack(order + "I", gps_at))], ifd0_at)
    gps_entries = [
        (0x0001, 2, 2, b"N\0"),
        (0x0002, 5, 3, _rationals(order, list(lat))),
        (0x0003, 2, 2, b"W\0"),
        (0x0004, 5, 3, _rationals(order, list(lon))),
    ]
    gps_ifd, gps_extra = _ifd(order, gps_entries, gps_at)
    return mark + struct.pack(order + "I", ifd0_at) + ifd0 + extra0 + gps_ifd + gps_extra


def jpeg_with_exif(tiff: bytes) -> bytes:
    import struct

    app1 = b"Exif\0\0" + tiff
    return b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xda\0\x02" + bytes(64) + b"\xff\xd9"


@pytest.mark.parametrize("order", ["<", ">"])
def test_exif_gps_in_a_jpeg_fails(tree, capsys, order):
    (tree / "car.jpg").write_bytes(jpeg_with_exif(exif_tiff(order)))
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "car.jpg" in out
    assert "EXIF GPS position" in out
    assert "car.jpg:1: EXIF GPS position: values hidden" in out, "the log must not repeat the place"


def test_exif_gps_in_a_png_exif_chunk_fails(tree):
    import struct
    import zlib

    tiff = exif_tiff()
    chunk = struct.pack(">I", len(tiff)) + b"eXIf" + tiff + struct.pack(">I", zlib.crc32(b"eXIf" + tiff))
    (tree / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n" + chunk)
    assert cpd.main(["--root", str(tree)]) == 1


def test_exif_gps_in_a_bare_tiff_fails(tree):
    (tree / "scan.tif").write_bytes(exif_tiff(">"))
    assert cpd.main(["--root", str(tree)]) == 1


def test_exif_gps_in_history_fails(tree, capsys):
    init_repo(tree)
    (tree / "car.jpg").write_bytes(jpeg_with_exif(exif_tiff()))
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    git(tree, "rm", "-q", "car.jpg")
    git(tree, "commit", "-qm", "rm")
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "EXIF GPS position" in capsys.readouterr().out


def test_exif_without_gps_passes(tree):
    (tree / "car.jpg").write_bytes(jpeg_with_exif(exif_tiff(gps=False)))
    assert cpd.main(["--root", str(tree)]) == 0


def test_exif_gps_with_no_fix_passes(tree):
    zero = ((0, 1), (0, 1), (0, 1))
    (tree / "car.jpg").write_bytes(jpeg_with_exif(exif_tiff(lat=zero, lon=zero)))
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "blob",
    [
        b"Exif\0\0II*\0\xff\xff\xff\xff",  # IFD offset past the end
        b"Exif\0\0MM\0*\0\0\0\x08\xff\xff",  # entry count past the end
        b"Exif\0\0II*\0\x08\0\0\0\x01\0\x25\x88\x04\0\x01\0\0\0\xf0\xff\0\0",  # GPS pointer past the end
    ],
)
def test_truncated_exif_does_not_crash(tree, blob):
    (tree / "bad.jpg").write_bytes(b"\xff\xd8\xff\xe1\0\x30" + blob + b"\0")
    assert cpd.main(["--root", str(tree)]) == 0


def test_xmp_gps_fails(tree):
    write(tree, "photo.xmp", "<rdf:Description exif:GPS" + 'Latitude="' + "12,34.5678N" + '"/>\n')
    assert cpd.main(["--root", str(tree)]) == 1


# Round 1 review of slice 1h. Coordinates and emails are joined at runtime so this file stays clean.
LAT, LON = "40." + "44612", "79." + "98234"


def kinds(capsys) -> str:
    return capsys.readouterr().out


def test_vin_in_a_sqlite_file_fails(tree, capsys):
    import sqlite3

    con = sqlite3.connect(tree / "scans.db")
    con.execute("create table scan (vin text)")
    con.execute("insert into scan values (?)", (FAKE_VIN,))
    con.commit()
    con.close()
    assert cpd.main(["--root", str(tree)]) == 1
    assert "scans.db (binary)" in kinds(capsys)


def test_vin_in_a_zero_padded_binary_fails(tree, capsys):
    (tree / "pad.bin").write_bytes(bytes(4096) + b"vin " + FAKE_VIN.encode() + bytes(100))
    assert cpd.main(["--root", str(tree)]) == 1
    assert "full VIN" in kinds(capsys)


def test_utf16be_run_inside_a_binary_file_fails(tree, capsys):
    (tree / "doc.bin").write_bytes(bytes(range(1, 256)) * 40 + f"vin {FAKE_VIN}".encode("utf-16-be") + b"\x01")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "full VIN" in kinds(capsys)


def test_uppercase_email_shaped_noise_in_a_binary_file_passes(tree):
    (tree / "blob.bin").write_bytes(b"\0\x01c" + b"@" + b"Qx9.JP\0" + b"y" + b"@" + b"kW.MX\0")
    assert cpd.main(["--root", str(tree)]) == 0


def test_history_finds_a_vin_in_a_name_whose_contents_sit_elsewhere(tree, capsys):
    init_repo(tree)
    write(tree, "a.txt", "")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "one")
    write(tree, f"scan-{FAKE_VIN}.txt", "")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "two")
    git(tree, "rm", "-q", f"scan-{FAKE_VIN}.txt")
    git(tree, "commit", "-qm", "three")
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "paths in history:" in kinds(capsys)


def test_history_finds_a_vin_in_a_branch_name(tree, capsys):
    init_repo(tree)
    git(tree, "commit", "-q", "--allow-empty", "-m", "one")
    git(tree, "branch", f"car-{FAKE_VIN}")
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "ref names:" in kinds(capsys)


def test_history_finds_a_spelled_out_email_in_a_commit_message(tree, capsys):
    init_repo(tree)
    git(tree, "commit", "-q", "--allow-empty", "-m", "mail {} [at] {} [dot] {}".format(*SPELLED))
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "commit metadata" in kinds(capsys)


@pytest.mark.parametrize(
    "text",
    [
        f"{LAT}N {LON}W",
        f"{LAT} N, {LON} W",
        f"{LAT}° N, {LON}° W",
        "40°" + "26′46″N 79°" + "58′56″W",
        "40 " + "26.767 N, 79 " + "58.933 W",
        "GPS Position: 40 deg " + "26' 46.32\" N, 79 deg " + "58' 56.10\" W",
    ],
)
def test_hemisphere_coordinates_fail(tree, capsys, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "lat/long pair (N/S, E/W)" in kinds(capsys)


@pytest.mark.parametrize(
    "text",
    [
        '{"type": "Point", "coordinates": [-' + "79.9823," + "40.4461]}",  # GeoJSON, 4 places, bare comma
        "We parked at " + LAT + ", -" + LON + ".",  # end of a sentence
    ],
)
def test_more_coordinate_shapes_fail(tree, capsys, text):
    write(tree, "geo.txt", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "lat/long pair" in kinds(capsys)


@pytest.mark.parametrize(
    "text",
    [
        "103" + ".81980,1" + ".35210,15.0",  # KML lon, lat, altitude near the equator
        "-0." + "18653 -78." + "46780 2800.5",
    ],
)
def test_coordinates_with_altitude_fail(tree, capsys, text):
    write(tree, "track.kml", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "lat/long pair" in kinds(capsys)


def test_file_named_after_an_email_fails(tree, capsys):
    write(tree, "exports/someone" + "@" + "mailbox.net.json", "{}\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "file paths:" in kinds(capsys)


def test_label_then_space_fails(tree, capsys):
    write(tree, "notes.md", "la" + "t " + LAT + " lo" + "n -" + LON + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "labelled coordinate" in kinds(capsys)


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-08T10:00:01.123456,45.123456",  # microsecond timestamp, then a column
        "0.12345,-0.43210,4.71234",  # sensor columns
        "7,3.14159,2.71828,1.41421",
        "expected = [0.5678, 1.2345, 2.3456]",
        "1.2345 6.54321 2.34567 8.76543",
    ],
)
def test_sensor_rows_and_float_lists_pass(tree, text):
    write(tree, "obd.csv", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_gps_row_under_a_lat_lon_header_fails(tree, capsys):
    header = ",".join(["time", "la" + "t", "lo" + "n", "speed"])
    write(tree, "drive.csv", header + "\n" + ",".join(["1.5", "1." + "23456", "2." + "34567", "3.5"]) + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "lat/long pair" in kinds(capsys)


@pytest.mark.parametrize(
    "text",
    [
        "{0}" + "@" + "{1} dot {2}",  # real @, spelled-out dot
        "{0} [at] {1} [.] {2}",
        "{0}" + "@" + "{1}[.]{2}",
        "{0} at {1} (.) {2}",
    ],
)
def test_more_disguised_emails_fail(tree, capsys, text):
    write(tree, "CONTRIBUTING.md", text.format(*SPELLED) + "\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = kinds(capsys)
    assert "email address (spelled out)" in out
    assert "mailbox" not in out


@pytest.mark.parametrize(
    "text",
    [
        "I work at Google dot com.",
        "the value at index dot com",
        "available at github dot io",
        "Look at gm" + "ail.com later.",
        "tell me at gm" + "ail.com",
        "stay at hotel dot com",
        "talk at length dot org",
    ],
)
def test_more_at_and_dot_prose_passes(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "text",
    [
        "attn = q" + "@" + "k.transpose(0, 1)",
        "y = w" + "@" + "x.shape",
        "pip install pkg" + "@" + "1.2.3.tar.gz",
        "see name" + "@" + "x.lock and a" + "@" + "b.yaml",
        "scp user" + "@" + "host.local:/tmp/x",
    ],
)
def test_code_and_file_names_with_at_pass(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0


@pytest.mark.parametrize(
    "text",
    [
        "6898e5bf d36c6930" + "3 0942b9d",  # three short shas
        "commits 0123456789" + "abcdef0",  # 17 lowercase hex characters
    ],
)
def test_hex_runs_are_not_vins(tree, text):
    write(tree, "notes.md", text + "\n")
    assert cpd.main(["--root", str(tree)]) == 0


# Local block list (gitignored): terms such as the owner's own car names, checked only where the file exists.
BLOCKED = "Zorbo" + "mobile"  # made up, built at runtime


def test_block_list_file_is_gitignored():
    ignored = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", cpd.BLOCKLIST_PATH], capture_output=True
    )
    assert ignored.returncode == 0, f"{cpd.BLOCKLIST_PATH} must be in .gitignore"


def test_no_block_list_skips_the_check(tree):
    write(tree, "notes.md", f"My {BLOCKED} needs brakes.\n")
    assert cpd.main(["--root", str(tree)]) == 0


def test_blocked_term_fails_without_printing_it(tree, capsys):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    write(tree, "notes.md", "fine\n" + f"My {BLOCKED.upper()} needs brakes.\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "notes.md:2: blocked term" in out
    assert BLOCKED.lower() not in out.lower(), "the log must not repeat a blocked term"
    assert cpd.BLOCKLIST_PATH not in [ln.split(":")[0] for ln in out.splitlines()], "the list never flags itself"


def test_blocked_term_in_a_path_fails(tree):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    write(tree, f"fixtures/{BLOCKED.lower()}/scan.json", "{}\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_allowed_phrase_passes(tree):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\nallow = ["github.com/someone/{BLOCKED}-data"]\n')
    write(tree, "NOTICE", f"Data from https://github.com/someone/{BLOCKED}-data, CC BY-SA 4.0.\n")
    assert cpd.main(["--root", str(tree)]) == 0
    write(tree, "NOTICE", f"Data from https://github.com/someone/{BLOCKED}-data for my {BLOCKED}.\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_explicit_block_list_path(tree, tmp_path_factory):
    outside = tmp_path_factory.mktemp("private") / "list.toml"
    outside.write_text(f'terms = ["{BLOCKED}"]\n', encoding="utf-8")
    write(tree, "notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree), "--blocklist", str(outside)]) == 1


def test_blocked_term_in_history_fails(tree, capsys):
    init_repo(tree)
    write(tree, "notes.md", f"{BLOCKED}\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    git(tree, "rm", "-q", "notes.md")
    git(tree, "commit", "-qm", "rm")
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    assert cpd.main(["--root", str(tree)]) == 0
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    assert "blocked term" in capsys.readouterr().out


def test_blocked_term_in_a_commit_message_fails(tree):
    init_repo(tree)
    git(tree, "commit", "-q", "--allow-empty", "-m", f"fix the {BLOCKED} scan")
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    assert cpd.main(["--root", str(tree), "--history"]) == 1


def test_missing_explicit_block_list_is_an_error(tree, capsys):
    assert cpd.main(["--root", str(tree), "--blocklist", str(tree / "nope.toml")]) == 2
    assert "--blocklist" in capsys.readouterr().out


def test_blocked_term_in_a_historical_path_is_masked(tree, capsys):
    init_repo(tree)
    write(tree, f"fixtures/{BLOCKED.lower()}/notes.md", f"{BLOCKED}\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "add")
    git(tree, "rm", "-rq", "fixtures")
    git(tree, "commit", "-qm", "rm")
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    assert cpd.main(["--root", str(tree), "--history"]) == 1
    out = capsys.readouterr().out
    assert "fixtures/term 1/notes.md@" in out
    assert BLOCKED.lower() not in out.lower()


def test_other_findings_in_a_blocked_path_are_masked(tree, capsys):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    write(tree, f"{BLOCKED}-scan.md", f"VIN: {FAKE_VIN}\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "term 1-scan.md:1: full VIN" in out
    assert BLOCKED.lower() not in out.lower()


@pytest.mark.parametrize(
    "toml",
    [
        'terms = ["unclosed\n',  # not TOML
        f'terms = "{BLOCKED}"\n',  # a string, not a list
        "terms = [42]\n",  # a number in terms
        f'terms = ["{BLOCKED}"]\nallow = "x"\n',  # allow not a list
        f'terms = ["{BLOCKED}"]\nallow = [1]\n',  # a number in allow
    ],
    ids=["malformed", "string-terms", "number-in-terms", "string-allow", "number-in-allow"],
)
def test_bad_block_list_is_a_usage_error(tree, capsys, toml):
    write(tree, cpd.BLOCKLIST_PATH, toml)
    write(tree, "notes.md", "fine\n")
    assert cpd.main(["--root", str(tree)]) == 2
    out = capsys.readouterr().out
    assert cpd.BLOCKLIST_PATH in out and "Fix:" in out
    assert "Traceback" not in out


@pytest.mark.parametrize(
    "allow",
    [BLOCKED, BLOCKED.lower(), f" {BLOCKED}. ", BLOCKED[:5], f"{BLOCKED} {BLOCKED}"],
    ids=["same", "other-case", "only-punctuation-beyond", "part-of-term", "term-twice"],
)
def test_allow_that_covers_a_whole_term_is_refused(tree, capsys, allow):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\nallow = ["{allow}"]\n')
    write(tree, "notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree)]) == 2
    out = capsys.readouterr().out
    assert "allow entry 1" in out and "Fix:" in out
    assert BLOCKED.lower() not in out.lower()


def test_findings_name_the_block_list_actually_read(tree, tmp_path_factory, capsys):
    outside = tmp_path_factory.mktemp("private") / "my-list.toml"
    outside.write_text(f'terms = ["{BLOCKED}"]\n', encoding="utf-8")
    write(tree, "notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree), "--blocklist", str(outside)]) == 1
    out = capsys.readouterr().out
    assert f"term 1 of {outside}" in out
    assert cpd.BLOCKLIST_PATH not in out.split("Fix:")[0]


# Ticket 29: look-alikes, blank and repeated terms, and a TOML error that would quote a term.
def _fullwidth(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def test_a_full_width_look_alike_of_a_term_fails_and_is_masked(tree, capsys):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    write(tree, f"{_fullwidth(BLOCKED)}.md", f"My {_fullwidth(BLOCKED)} needs brakes.\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "term 1.md:1: blocked term" in out
    assert BLOCKED.lower() not in cpd.fold(out)


def test_a_look_alike_written_in_the_list_matches_plain_text(tree):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{_fullwidth(BLOCKED.upper())}"]\n')
    write(tree, "notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree)]) == 1


@pytest.mark.parametrize("blank", ["", "   ", "\\t"], ids=["empty", "spaces", "tab"])
def test_a_blank_term_is_a_usage_error(tree, capsys, blank):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}", "{blank}"]\n')
    assert cpd.main(["--root", str(tree)]) == 2
    out = capsys.readouterr().out
    assert f"{cpd.BLOCKLIST_PATH}: term 2 is empty or only spaces" in out and "Fix:" in out


def test_a_repeated_term_warns_by_number_and_still_checks(tree, capsys):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}", "brakes", "{BLOCKED.upper()}"]\n')
    write(tree, "notes.md", "fine\n")
    assert cpd.main(["--root", str(tree)]) == 0
    out = capsys.readouterr().out
    assert f"personal-data check: warning: {cpd.BLOCKLIST_PATH}: term 3 repeats term 1. Fix: drop the copy." in out
    assert BLOCKED.lower() not in out.lower()
    write(tree, "notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree)]) == 1


def test_a_toml_error_never_echoes_a_table_name(tree, capsys):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["x1"]\n[{BLOCKED}]\na = 1\n[{BLOCKED}]\nb = 2\n')
    assert cpd.main(["--root", str(tree)]) == 2
    out = capsys.readouterr().out
    assert out.strip() == (
        f"personal-data check: {cpd.BLOCKLIST_PATH}: not valid TOML (line 4). Fix: see the example in CONTRIBUTING.md."
    )


@pytest.mark.parametrize("hidden", ["­", "​", "‍", "﻿"], ids=["soft-hyphen", "zwsp", "zwj", "bom"])
def test_soft_hyphens_and_zero_width_characters_are_ignored(tree, capsys, hidden):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}"]\n')
    write(tree, "notes.md", f"My {BLOCKED[:5]}{hidden}{BLOCKED[5:]} needs brakes.\n")
    assert cpd.main(["--root", str(tree)]) == 1
    assert "notes.md:1: blocked term" in capsys.readouterr().out


def test_masking_never_rewrites_its_own_term_n(tree, capsys):
    write(tree, cpd.BLOCKLIST_PATH, f'terms = ["{BLOCKED}", "erm"]\n')  # "erm" sits inside every "term N"
    write(tree, f"{BLOCKED}-notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree)]) == 1
    out = capsys.readouterr().out
    assert "term 1-notes.md:1: blocked term" in out
    assert "tterm" not in out and "tterm 2" not in out


def test_a_blocklist_path_holding_a_term_prints_masked(tree, tmp_path_factory, capsys):
    outside = tmp_path_factory.mktemp("private") / BLOCKED.lower() / "list.toml"
    outside.parent.mkdir()
    outside.write_text(f'terms = ["{BLOCKED}", "{BLOCKED}"]\n', encoding="utf-8")
    write(tree, "notes.md", f"{BLOCKED}\n")
    assert cpd.main(["--root", str(tree), "--blocklist", str(outside)]) == 1
    out = capsys.readouterr().out
    assert "Fix:" in out and "/term 1/list.toml" in out.split("Fix:")[-1]
    assert "warning:" in out
    assert BLOCKED.lower() not in out.lower()
