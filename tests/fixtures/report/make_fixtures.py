"""Writes the synthetic demo car for tests/test_report.py. Made-up data only: an allow-listed fake VIN (FAKE0X in
the middle), no places, no names. Run from the repo root: python tests/fixtures/report/make_fixtures.py"""

import json
from pathlib import Path

CAR = Path(__file__).resolve().parent / "demo-car"
VIN = "1FAFAKE0XCW123456"  # in scripts/personal-data-allowlist.toml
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


def m06(mid, name, tid, value, lo, hi, units, status, index=0):
    return {
        "mid": mid,
        "mid_name": name,
        "tid": tid,
        "tid_name": None,
        "index": index,
        "value": value,
        "min": lo,
        "max": hi,
        "units": units,
        "status": status,
    }


def scan(stamp, codes, mil, incomplete, miles, warmups, mode06):
    readiness = {
        m: "not_supported" if m in NOT_SUPPORTED else ("incomplete" if m in incomplete else "complete")
        for m in MONITORS
    }
    return {
        "schema": 1,
        "source": "obd_tool",
        "file": f"scan_{stamp}",
        "taken_at": stamp[:10] + "T" + stamp[11:13] + ":" + stamp[13:],
        "battery_v": 12.6,
        "protocol": "ISO 15765-4 (CAN 11/500)",
        "vin": VIN,
        "vin_last6": VIN[-6:],
        "calibration": {"calid": {}, "cvn": {}},
        "ecus": {"PCM": {"header": "7E8", **codes}},
        "codes": codes,
        "mil": mil,
        "dtc_count": len(codes["stored"]),
        "ignition": "spark",
        "readiness": readiness,
        "since_clear": {"distance_km": round(miles * 1.609344, 3), "warmups": warmups, "minutes": 3000.0},
        "mil_on": {"distance_km": 0.0, "minutes": 0.0},
        "pids": {},
        "freeze_frame": {"dtc": None, "pids": {}},
        "mode06": mode06,
        "raw_dtc": {},
        "not_read": [],
    }


SCANS = [
    scan(
        "2026-11-02_0910",
        {"stored": [], "pending": [], "permanent": []},
        False,
        [],
        900,
        50,
        [
            m06(0x01, "Oxygen Sensor Monitor Bank 1 - Sensor 1", 0x01, 0.44, 0.2, 0.9, "V", "PASS"),
            m06(0x21, "Catalyst Monitor Bank 1", 0x80, 0.6, 0.0, 0.75, "ratio", "PASS"),
        ],
    ),
    scan(
        "2026-11-20_1630",
        {"stored": ["P0420"], "pending": ["P0171"], "permanent": ["P0420"]},
        True,
        ["EVAPORATIVE_SYSTEM_MONITORING"],
        1000,
        60,
        [
            m06(0x01, "Oxygen Sensor Monitor Bank 1 - Sensor 1", 0x01, 0.45, 0.2, 0.9, "V", "PASS"),
            m06(0x21, "Catalyst Monitor Bank 1", 0x80, 0.81, 0.0, 0.75, "ratio", "FAIL"),
            m06(0x3C, "EVAP Monitor (0.020in)", 0x80, 0.0, 0.0, 0.0, "", "NOT RUN"),
        ],
    ),
]

FIXES = {
    "schema": 1,
    "fixes": [
        {
            "id": "2026-10-01_1",
            "date": "2026-10-01",
            "odometer": 98000,
            "work": "Replaced gas cap",
            "codes": ["P0455"],
            "baseline_scan": "scan_2026-11-02_0910",
            "cleared": False,
            "cleared_at": None,
            "parts_cost": 20.0,
            "created_at": "2026-10-01T10:00:00",
            "status": "held",
            "decided": {"P0455": "held"},
            "checks": [],
        },
        {
            "id": "2026-11-21_1",
            "date": "2026-11-21",
            "odometer": 99100,
            "work": "Replaced upstream oxygen sensor",
            "codes": ["P0420", "P0171"],
            "baseline_scan": "scan_2026-11-20_1630",
            "cleared": True,
            "cleared_at": None,
            "parts_cost": 60.0,
            "created_at": "2026-11-21T09:00:00",
            "status": "open",
            "checks": [],
        },
    ],
}

REPAIR_LOG = (
    "date,odometer,work_done,codes_before,codes_after,parts_cost,notes\n"
    '2026-10-01,98000,"Replaced gas cap",P0455,"cleared",20,""\n'
    '2026-10-15,98400,"[maint:oil] Oil change",,,40,""\n'
    '2026-11-21,99100,"Replaced upstream oxygen sensor","P0420 P0171","cleared",60,"waiting on drive cycle"\n'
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
    "vehicle": {"year": 2012, "make": "Demo", "model": "Sedan", "vin": VIN, "vin_source": "listing", "mileage": 99000},
    "listing": {"asking_price": None},
    "checks": [
        check("stored_codes", "No stored codes", "high", "fail", "P0420"),
        check("mil_off", "Check engine light off", "high", "fail", "on"),
        check("battery", "Battery voltage", "medium", "pass", "12.6 V"),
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
        "computed_at": "2026-11-22T12:00:00",
    },
}


def main():
    (CAR / "scans").mkdir(parents=True, exist_ok=True)
    (CAR / "profile.md").write_text("# Demo car (synthetic)\n\nMade-up test car. VIN ending 123456.\n")
    for rec in SCANS:
        (CAR / "scans" / f"{rec['file']}.json").write_text(json.dumps(rec, indent=1) + "\n")
    (CAR / "fixes.json").write_text(json.dumps(FIXES, indent=1) + "\n")
    (CAR / "repair-log.csv").write_text(REPAIR_LOG)
    (CAR / "scorecard.json").write_text(json.dumps(SCORECARD, indent=1) + "\n")


if __name__ == "__main__":
    main()
