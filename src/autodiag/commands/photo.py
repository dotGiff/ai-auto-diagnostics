"""`autodiag photo <image>`: convert a photo or screenshot (HEIC, PNG, JPEG, ...) to a small JPEG with no metadata
(no GPS, camera or dates), saved to <vehicle>/photos/<name>.jpg (never replacing one) or exactly `--out`. Uses `sips`
on macOS, else the `[photo]` extra (Pillow, pillow-heif) or ImageMagick. Never touches the car or the adapter.
See autodiag.capture.photo."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag.capture import photo
from autodiag.commands._common import add_vehicle_argument, vehicle_dir
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("image", help="the photo or screenshot to convert")
    parser.add_argument("--out", metavar="PATH", help="write exactly this JPEG (refuses to overwrite)")
    parser.add_argument("--max", type=int, default=1400, help="longest side in pixels (default 1400)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    src = Path(ns.image).expanduser()
    if not src.is_file():
        raise DataError("image_not_found", f"No image file at {src}.", "Pass the path of a photo or screenshot.")
    if ns.max < 16:
        raise UsageError("bad_max", f"--max must be 16 pixels or more, got {ns.max}.", "Pass e.g. --max 1400.")
    if ns.out:
        dst = Path(ns.out).expanduser()
        if dst.suffix.lower() not in (".jpg", ".jpeg"):
            raise UsageError("bad_out", f"{dst} is not a .jpg path.", "Pass an --out ending in .jpg.")
    else:
        dst = vehicle_dir(ns, write=True) / "photos" / f"{src.stem}.jpg"
    try:
        path, how = photo.convert(src, dst, ns.max, exact=bool(ns.out))
    except FileExistsError as ex:
        raise UsageError("out_exists", f"{dst} already exists; not overwriting it.", "Pick another --out.") from ex
    except photo.NoConverter as ex:
        raise DataError("no_image_converter", str(ex), photo.NO_CONVERTER) from ex
    except ValueError as ex:  # the converter's output isn't a JPEG; nothing was kept
        raise DataError("bad_image", f"Converting {src.name} gave no usable JPEG ({ex}).", photo.NO_CONVERTER) from ex
    return Result(data={"photo": str(path), "converter": how}, text=f"Converted with {how}.", files=[str(path)])


COMMAND = Command(
    name="photo",
    summary="Convert a photo or screenshot to a small JPEG with no metadata (no GPS), into the vehicle's photos/.",
    run=_run,
    result_keys=("photo", "converter"),
    add_arguments=_add_arguments,
    example_argv=("photo.jpg", "--vehicle", "demo-car"),
    error_argv=("no-such-photo.jpg", "--vehicle", "demo-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
