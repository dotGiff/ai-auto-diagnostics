"""Writes examples/demo-car: a made-up car for the README walk. Nothing in it came from a real car: the VIN is fake
(FAKE0X in the middle, on scripts/personal-data-allowlist.toml), the make and model are invented, and there are no
places or names. tests/test_demo_car.py checks the folder still matches this script.

Run from the repo root: python examples/make_demo_car.py"""

import json
import sys
from pathlib import Path

CAR = Path(__file__).resolve().parent / "demo-car"
VIN = "9ZZFAKE0XGA100023"
VEHICLE = {"year": 2016, "make": "Example", "model": "Demo Wagon"}
MONITORS = [
    "MISFIRE_MONITORING",
    "FUEL_SYSTEM_MONITORING",
    "COMPONENT_MONITORING",
    "CATALYST_MONITORING",
    "HEATED_CATALYST_MONITORING",
    "EVAPORATIVE_SYSTEM_MONITORING",
    "SECONDARY_AIR_SYSTEM_MONITORING",
    "OXYGEN_SENSOR_MONITORING",
    "OXYGEN_SENSOR_HEATER_MONITORING",
    "EGR_VVT_SYSTEM_MONITORING",
]
NOT_SUPPORTED = {"HEATED_CATALYST_MONITORING", "SECONDARY_AIR_SYSTEM_MONITORING"}


def m06(mid, name, tid, value, lo, hi, units, status):
    return {
        "mid": mid,
        "mid_name": name,
        "tid": tid,
        "tid_name": None,
        "index": 0,
        "value": value,
        "min": lo,
        "max": hi,
        "units": units,
        "status": status,
    }


def pids(coolant, stft1, ltft1, ltft2):
    """A key-on PID snapshot (made-up values)."""
    return {
        "FUEL_STATUS": {"value": "Closed loop", "units": None},
        "COOLANT_TEMP": {"value": coolant, "units": "degree_Celsius"},
        "SHORT_FUEL_TRIM_1": {"value": stft1, "units": "percent"},
        "LONG_FUEL_TRIM_1": {"value": ltft1, "units": "percent"},
        "LONG_FUEL_TRIM_2": {"value": ltft2, "units": "percent"},
        "RPM": {"value": 0.0, "units": "rpm"},
        "CONTROL_MODULE_VOLTAGE": {"value": 12.4, "units": "volt"},
    }


def scan(stamp, codes, mil, incomplete, miles, warmups, mode06, snapshot, freeze_frame):
    readiness = {
        m: "not_supported" if m in NOT_SUPPORTED else ("incomplete" if m in incomplete else "complete")
        for m in MONITORS
    }
    return {
        "schema": 1,
        "source": "obd_tool",
        "file": f"scan_{stamp}",
        "taken_at": stamp[:10] + "T" + stamp[11:13] + ":" + stamp[13:],
        "battery_v": 12.5,
        "protocol": "ISO 15765-4 (CAN 11/500)",
        "vin": VIN,
        "vin_last6": VIN[-6:],
        "calibration": {"calid": {"PCM": ["DEMOCAL-0042"]}, "cvn": {"PCM": ["1A2B3C4D"]}},
        "ecus": {"PCM": {"header": "7E8", **codes}},
        "codes": codes,
        "mil": mil,
        "dtc_count": len(codes["stored"]),
        "ignition": "spark",
        "readiness": readiness,
        "since_clear": {"distance_km": round(miles * 1.609344, 3), "warmups": warmups, "minutes": 2400.0},
        "mil_on": {"distance_km": 0.0, "minutes": 0.0},
        "pids": snapshot,
        "freeze_frame": freeze_frame,
        "mode06": mode06,
        "raw_dtc": {},
        "not_read": [],
    }


O2 = "Oxygen Sensor Monitor Bank 1 - Sensor 1"
CAT = "Catalyst Monitor Bank 1"
SCANS = [
    scan(
        "2026-09-05_1015",
        {"stored": [], "pending": [], "permanent": []},
        False,
        [],
        700,
        40,
        [
            m06(0x01, O2, 0x01, 0.46, 0.2, 0.9, "V", "PASS"),
            m06(0x21, CAT, 0x80, 0.38, 0.0, 0.75, "ratio", "PASS"),
        ],
        pids(31.0, 0.8, 2.3, 1.6),
        {"dtc": None, "pids": {}},  # no code set, so the car keeps no freeze frame
    ),
    scan(
        "2026-10-12_1740",
        {"stored": ["P0171"], "pending": ["P0174"], "permanent": ["P0171"]},
        True,
        ["EVAPORATIVE_SYSTEM_MONITORING"],
        820,
        48,
        [
            m06(0x01, O2, 0x01, 0.31, 0.2, 0.9, "V", "PASS"),
            m06(0x21, CAT, 0x80, 0.52, 0.0, 0.75, "ratio", "PASS"),
            m06(0x3C, "EVAP Monitor (0.020in)", 0x80, 0.0, 0.0, 0.0, "", "NOT RUN"),
        ],
        pids(29.0, 3.1, 17.2, 15.6),
        {
            "dtc": "P0171",
            "pids": {
                "FUEL_STATUS": {"value": "Closed loop", "units": None},
                "COOLANT_TEMP": {"value": 88.0, "units": "degree_Celsius"},
                "RPM": {"value": 760.0, "units": "rpm"},
                "SHORT_FUEL_TRIM_1": {"value": 6.3, "units": "percent"},
                "LONG_FUEL_TRIM_1": {"value": 19.5, "units": "percent"},
            },
        },
    ),
]

FIXES = {
    "schema": 1,
    "fixes": [
        {
            "id": "2026-10-13_1",
            "date": "2026-10-13",
            "odometer": 64250,
            "work": "Replaced cracked intake vacuum hose",
            "codes": ["P0171", "P0174"],
            "baseline_scan": "scan_2026-10-12_1740",
            "cleared": False,
            "cleared_at": None,
            "parts_cost": 18.0,
            "created_at": "2026-10-13T11:00:00",
            "status": "open",
            "checks": [],
        },
    ],
}

REPAIR_LOG = (
    "date,odometer,work_done,codes_before,codes_after,parts_cost,notes\n"
    '2026-08-20,63500,"[maint:oil] Oil change",,,45,""\n'
    '2026-10-13,64250,"Replaced cracked intake vacuum hose","P0171 P0174","",18,"codes not cleared; '
    'waiting to see if they come back"\n'
)


def check(cid, label, severity, status, value=None):
    return {
        "id": cid,
        "group": "obd",
        "label": label,
        "source": "obd",
        "severity": severity,
        "dealbreaker": False,
        "status": status,
        "value": value,
        "detail": None,
    }


SCORECARD = {
    "schema": 1,
    "vehicle": {**VEHICLE, "vin": VIN, "vin_source": "listing", "mileage": 64000},
    "listing": {"asking_price": None},
    "checks": [
        check("stored_codes", "No stored codes", "high", "fail", "P0171"),
        check("mil_off", "Check engine light off", "high", "fail", "on"),
        check("battery", "Battery voltage", "medium", "pass", "12.5 V"),
        check("title_clean", "Clean title", "high", "pending"),
        check("test_drive", "Test drive", "medium", "pending"),
    ],
    "repairs": [],
    "grade": {
        "letter": "D",
        "label": "Walk away or negotiate hard",
        "price": None,
        "price_is_assumed": False,
        "provisional": True,
        "red_flags": ["mil_off", "stored_codes"],
        "pending_high": ["title_clean"],
        "cant_judge": [],
        "dealbreakers": [],
        "computed_at": "2026-10-12T18:00:00",
    },
}

PROFILE = f"""# Demo car (made up)

- Year: {VEHICLE["year"]}
- Make: {VEHICLE["make"]}
- Model: {VEHICLE["model"]}
- VIN ending: {VIN[-6:]}

A made-up car for trying autodiag without an adapter. Every number in this folder is invented.
"""


def write(car: Path = CAR) -> None:
    (car / "scans").mkdir(parents=True, exist_ok=True)
    (car / "profile.md").write_text(PROFILE, encoding="utf-8")
    for rec in SCANS:
        (car / "scans" / f"{rec['file']}.json").write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    (car / "fixes.json").write_text(json.dumps(FIXES, indent=1) + "\n", encoding="utf-8")
    (car / "repair-log.csv").write_text(REPAIR_LOG, encoding="utf-8")
    (car / "scorecard.json").write_text(json.dumps(SCORECARD, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write(Path(sys.argv[1]) if len(sys.argv) > 1 else CAR)
