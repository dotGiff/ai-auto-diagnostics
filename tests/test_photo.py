"""capture/photo.py and `autodiag photo`. The strip tests are ported from the old repo's TestPhotoPrivacy
(tests/test_inspection.py); the recorded-photo test moves with the inspection walkthrough. The convert and command
tests are new.

Sample photos in tests/fixtures/photo/ are synthetic (flat-color drawings, no metadata): towel and tread.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from autodiag.capture import photo
from autodiag.cli import main

PHOTOS = Path(__file__).resolve().parent / "fixtures" / "photo"


def gps_jpeg(src, orientation=6):
    """A copy of a fixture with a planted EXIF block (GPS IFD + a marker string), a comment, XMP and trailing bytes
    after the end marker, the way phone photos carry them."""
    data = (PHOTOS / src).read_bytes()

    def le(v, n):
        return v.to_bytes(n, "little")

    # little-endian TIFF: IFD0 with Orientation and a GPS IFD pointer; GPS IFD with GPSLatitudeRef 'N'
    t = bytearray(b"II*\0" + le(8, 4))
    t += le(2, 2)
    t += le(0x0112, 2) + le(3, 2) + le(1, 4) + le(orientation, 2) + b"\0\0"
    t += le(0x8825, 2) + le(4, 2) + le(1, 4) + le(38, 4)
    t += le(0, 4)
    t += le(1, 2) + le(1, 2) + le(2, 2) + le(2, 4) + b"N\0\0\0"
    t += le(0, 4) + b"GPSSECRET planted"
    exif = b"Exif\0\0" + bytes(t)
    app1 = b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif
    xmp = b"http://ns.adobe.com/xap/1.0/\0<x:xmpmeta>GPSSECRET</x:xmpmeta>"
    app1x = b"\xff\xe1" + (len(xmp) + 2).to_bytes(2, "big") + xmp
    com = b"\xff\xfe" + (len(b"GPSSECRET owner") + 2).to_bytes(2, "big") + b"GPSSECRET owner"
    return data[:2] + app1 + app1x + com + data[2:] + b"GPSSECRET trailing"


def test_strip_removes_exif_gps_xmp_comment_trailer():
    dirty = gps_jpeg("towel.jpg")
    assert b"GPSSECRET" in dirty
    clean = photo.strip_jpeg_metadata(dirty)
    assert b"GPSSECRET" not in clean
    assert b"\x25\x88" not in clean, "no GPS IFD pointer tag"
    assert b"xap/1.0" not in clean
    assert clean.endswith(b"\xff\xd9")
    assert b"Exif\0\0MM" in clean, "orientation kept in a minimal EXIF block"
    assert photo._orientation(clean[clean.index(b"Exif") + 6 :]) == 6


def test_orientation_1_needs_no_exif_at_all():
    clean = photo.strip_jpeg_metadata(gps_jpeg("towel.jpg", orientation=1))
    assert b"GPSSECRET" not in clean and b"Exif" not in clean


def test_fixtures_carry_no_metadata():
    for p in PHOTOS.glob("*.jpg"):
        b = p.read_bytes()
        assert b"Exif" not in b, p.name
        assert photo.strip_jpeg_metadata(b) == b, p.name


def test_not_a_jpeg_is_refused():
    with pytest.raises(ValueError, match="not a JPEG"):
        photo.strip_jpeg_metadata(b"\x89PNG\r\n")


@pytest.mark.skipif(not shutil.which("sips"), reason="sips (macOS) decodes the stripped JPEG")
def test_stripped_jpeg_still_decodes(tmp_path):
    f = tmp_path / "s.jpg"
    f.write_bytes(photo.strip_jpeg_metadata(gps_jpeg("tread.jpg")))
    r = subprocess.run(["sips", "-g", "pixelWidth", str(f)], capture_output=True, text=True)
    assert "pixelWidth: 96" in r.stdout


def planting_converter(src, dst, mx):
    """A converter that, like sips and ImageMagick, copies the source's EXIF (GPS included) into its output."""
    dst.write_bytes(gps_jpeg("towel.jpg"))
    return True


def test_convert_strips_what_the_converter_copied(tmp_path, monkeypatch):
    monkeypatch.setattr(photo, "CONVERTERS", (planting_converter,))
    path, how = photo.convert(PHOTOS / "towel.jpg", tmp_path / "out.jpg")
    assert how == "planting_converter"
    assert b"GPSSECRET" not in path.read_bytes()


def test_convert_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(photo, "CONVERTERS", (planting_converter,))
    keep = tmp_path / "out.jpg"
    keep.write_bytes(b"keep")
    path, _ = photo.convert(PHOTOS / "towel.jpg", keep)
    assert path == tmp_path / "out_2.jpg" and keep.read_bytes() == b"keep"
    with pytest.raises(FileExistsError):
        photo.convert(PHOTOS / "towel.jpg", keep, exact=True)
    assert keep.read_bytes() == b"keep"


def test_no_converter_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(photo, "CONVERTERS", (lambda s, d, m: False,))
    with pytest.raises(photo.NoConverter):
        photo.convert(PHOTOS / "towel.jpg", tmp_path / "out.jpg")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not shutil.which("sips"), reason="needs sips (macOS)")
def test_sips_converts_and_resizes(tmp_path, monkeypatch):
    monkeypatch.setattr(photo, "CONVERTERS", (photo.with_sips,))
    src = tmp_path / "phone.jpg"
    src.write_bytes(gps_jpeg("tread.jpg"))
    path, how = photo.convert(src, tmp_path / "small.jpg", 48)
    assert how == "sips"
    assert b"GPSSECRET" not in path.read_bytes()
    r = subprocess.run(["sips", "-g", "pixelWidth", str(path)], capture_output=True, text=True)
    assert "pixelWidth: 48" in r.stdout


@pytest.fixture
def car(data_home):
    d = data_home / "vehicles" / "demo-car"
    d.mkdir(parents=True)
    return d


def test_command_saves_into_the_vehicle_photos(car, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(photo, "CONVERTERS", (planting_converter,))
    src = tmp_path / "IMG_0001.HEIC"
    src.write_bytes(b"not read by the fake converter")
    assert main(["photo", str(src), "--vehicle", "demo-car", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert Path(out["photo"]) == car / "photos" / "IMG_0001.jpg"
    assert out["files"] == [out["photo"]]
    assert b"GPSSECRET" not in Path(out["photo"]).read_bytes()


def test_command_refuses_to_overwrite_out(car, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(photo, "CONVERTERS", (planting_converter,))
    out = tmp_path / "taken.jpg"
    out.write_bytes(b"keep")
    assert main(["photo", str(PHOTOS / "towel.jpg"), "--out", str(out)]) == 2
    assert "not overwriting" in capsys.readouterr().err
    assert out.read_bytes() == b"keep"


def test_command_without_a_converter_names_the_extra(car, monkeypatch, capsys):
    monkeypatch.setattr(photo, "CONVERTERS", ())
    assert main(["photo", str(PHOTOS / "towel.jpg"), "--vehicle", "demo-car"]) == 4
    assert "[photo]" in capsys.readouterr().err
    assert not (car / "photos").exists() or not any((car / "photos").iterdir())


def test_converter_errors_try_the_next_and_leave_no_file(tmp_path, monkeypatch):
    def broken(src, dst, mx):
        raise OSError("cannot identify image file")

    monkeypatch.setattr(photo, "CONVERTERS", (broken, planting_converter))
    path, how = photo.convert(PHOTOS / "towel.jpg", tmp_path / "out.jpg")
    assert how == "planting_converter"
    monkeypatch.setattr(photo, "CONVERTERS", (broken,))
    with pytest.raises(photo.NoConverter):
        photo.convert(PHOTOS / "towel.jpg", tmp_path / "again.jpg")
    assert not (tmp_path / "again.jpg").exists()


def test_unstrippable_output_is_removed(tmp_path, monkeypatch):
    def not_a_jpeg(src, dst, mx):
        dst.write_bytes(b"\x89PNG GPSSECRET")
        return True

    monkeypatch.setattr(photo, "CONVERTERS", (not_a_jpeg,))
    with pytest.raises(ValueError):
        photo.convert(PHOTOS / "towel.jpg", tmp_path / "out.jpg")
    assert list(tmp_path.iterdir()) == []


def test_ctrl_c_mid_convert_leaves_no_file(tmp_path, monkeypatch):
    def interrupted(src, dst, mx):
        dst.write_bytes(gps_jpeg("towel.jpg"))
        raise KeyboardInterrupt

    monkeypatch.setattr(photo, "CONVERTERS", (interrupted,))
    with pytest.raises(KeyboardInterrupt):
        photo.convert(PHOTOS / "towel.jpg", tmp_path / "out.jpg")
    assert list(tmp_path.iterdir()) == []
