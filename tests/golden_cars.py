"""Synthetic cars for the scan golden fixtures (tests/fixtures/obd_decode): every reply as an ECU sends it.

The goldens were recorded with python-OBD 0.7.3 decoding these cars (see tests/fixtures/obd_decode/README.md);
`autodiag scan` must keep writing exactly those files from them. Synthetic data only: no real car's VIN or values.

Mode 02 (freeze frame) requests come in two spellings here on purpose. J1979 asks for a frame number (020C00) and
the ECU echoes it (42 0C 00 ...); python-OBD sent 020C and read the value right after the PID, so for it the car
answers without the frame byte. Both spellings carry the same value.
"""

VIN = "1FTFW1EF2EF123456"  # synthetic


def bitmap(base, pids):
    """Supported-PID reply data bytes (4) for the range base+1 .. base+0x20."""
    bits = 0
    for p in pids:
        if base < p <= base + 0x20:
            bits |= 1 << (base + 0x20 - p)
    return " ".join(f"{b:02X}" for b in bits.to_bytes(4, "big"))


def sup(mode, base, pids):
    return f"{0x40 + mode:02X} {base:02X} {bitmap(base, pids)}"


def ascii_hex(text):
    return " ".join(f"{ord(c):02X}" for c in text)


def freeze(pid, data):
    """Mode 02 frame 0 reply, in both spellings (see the module docstring)."""
    return {f"02{pid}": f"42 {pid} {data}", f"02{pid}00": f"42 {pid} 00 {data}"}


def m06(*records):
    return "46 " + " ".join(records)


# ------------------------------------------------------------------------------- CAN 11-bit, petrol, PCM + TCM
PCM_PIDS = {0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0B, 0x0C, 0x0D, 0x0F, 0x10, 0x11, 0x1C, 0x1F, 0x20}
PCM_PIDS |= {0x21, 0x30, 0x31, 0x33, 0x40, 0x42, 0x4D, 0x4E}
MIDS = {0x01, 0x02, 0x20, 0x21, 0x3A, 0x3B, 0x40, 0x41, 0x60, 0x80, 0xA0, 0xA2, 0xA3}


def _pcm_freeze():
    out = {}
    for pid, data in [
        ("0C", "1C 20"),  # 1800 rpm
        ("0D", "00"),
        ("05", "5A"),
        ("06", "85"),
        ("07", "7B"),
        ("0B", "21"),
        ("03", "01 00"),
    ]:
        out.update({k: {"7E8": v} for k, v in freeze(pid, data).items()})
    return out


CAN11_SPARK = {
    "protocol": "6",
    "volts": "12.6V",
    "replies": {
        "0100": {"7E8": sup(1, 0x00, PCM_PIDS), "7E9": sup(1, 0x00, {0x01, 0x05, 0x0C, 0x0D})},
        "0120": {"7E8": sup(1, 0x20, PCM_PIDS)},
        "0140": {"7E8": sup(1, 0x40, PCM_PIDS)},
        "0101": {"7E8": "41 01 83 27 E5 84", "7E9": "41 01 00 00 00 00"},
        "0102": {"7E8": "41 02 04 20"},
        "0103": {"7E8": "41 03 02 04"},
        "0105": {"7E8": "41 05 3D", "7E9": "41 05 64"},  # the TCM's own coolant reading must not be used
        "0106": {"7E8": "41 06 00"},
        "0107": {"7E8": "41 07 FF"},
        "0108": {"7E8": "41 08 80"},
        "0109": {"7E8": "41 09 7F"},
        "010B": {"7E8": "41 0B 1D"},
        "010C": {"7E8": "41 0C 0A 8A", "7E9": "41 0C 0A 80"},
        "0110": {"7E8": "41 10 00 07"},
        "0121": {"7E8": "41 21 00 28"},
        "0130": {"7E8": "41 30 0E"},
        "0131": {"7E8": "41 31 01 38"},
        "0142": {"7E8": "41 42 38 8C"},
        "014D": {"7E8": "41 4D 00 0A"},
        "014E": {"7E8": "41 4E 01 A4"},
        **_pcm_freeze(),
        "0600": {"7E8": sup(6, 0x00, MIDS)},
        "0620": {"7E8": sup(6, 0x20, MIDS)},
        "0640": {"7E8": sup(6, 0x40, MIDS)},
        "0660": {"7E8": sup(6, 0x60, MIDS)},
        "0680": {"7E8": sup(6, 0x80, MIDS)},
        "06A0": {"7E8": sup(6, 0xA0, MIDS)},
        # a maker TID before a standard one, a unit/scaling ID no table knows (dropped), two stray bytes
        "0601": {
            "7E8": m06(
                "01 85 10 00 16 00 00 01 2C",
                "01 01 0A 0E 66 00 00 FF FF",
                "01 86 50 00 01 00 00 00 02",
                "01 02 0A 01 C2 00 00 FF FF",
            )
            + " 00 00"
        },
        # the same TID twice: the later record wins
        "0602": {"7E8": m06("02 85 10 00 0A 00 00 01 2C", "02 05 10 00 30 00 00 00 C8", "02 85 10 00 14 00 00 01 2C")},
        "0621": {"7E8": m06("21 83 24 00 94 00 00 00 73")},
        "063A": {
            "7E8": m06(
                "3A 80 FE FD F6 F8 36 7F FF",
                "3A 81 FE 00 00 00 00 00 00",
                "3A 82 FE FD F6 80 00 F8 36",
            )
        },
        "063B": {"7E8": m06("3B 80 FE FF 9C F8 36 7F FF", "3B 81 FD 03 E8 FC 18 07 D0")},
        "0641": {"7E8": m06("41 81 14 03 E8 00 C8 0B B8", "41 82 0B 30 39 00 00 FF FF")},
        "06A2": {"7E8": m06("A2 0B 24 00 00 00 00 FF FF", "A2 0C 24 00 03 00 00 FF FF")},
        "06A3": {"7E8": m06("A3 0B 24 00 00 00 00 FF FF", "A3 0C 24 00 00 00 00 FF FF")},
        "0902": {"7E8": "49 02 01 " + ascii_hex(VIN)},
        "0904": {"7E8": "49 04 01 " + ascii_hex("TESTCAL-PCM-0001")},
        "0906": {"7E8": "49 06 01 1A 2B 3C 4D"},
        "03": {"7E8": "43 01 04 20", "7E9": "43 01 07 00"},
        "07": {"7E8": "47 00", "7E9": "47 00"},
        "0A": {"7E8": "4A 01 04 20", "7E9": "4A 00"},
    },
}

# ------------------------------------------------------------------------------- CAN 11-bit, diesel, PCM only
DIESEL_PIDS = {0x01, 0x03, 0x04, 0x05, 0x0B, 0x0C, 0x0D, 0x1C, 0x1F, 0x20, 0x21, 0x30, 0x31}
CAN11_DIESEL = {
    "protocol": "6",
    "volts": "12.2V",
    "replies": {
        "0100": {"7E8": sup(1, 0x00, DIESEL_PIDS)},
        "0120": {"7E8": sup(1, 0x20, DIESEL_PIDS)},
        "0101": {"7E8": "41 01 00 0F EB 40"},
        "0102": {"7E8": "41 02 00 00"},
        "0103": {"7E8": "41 03 00 00"},  # no single bit set: python-OBD read None
        "0105": {"7E8": "41 05 FF"},
        "010C": {"7E8": "41 0C 00 00"},
        "0121": {"7E8": "41 21 FF FF"},
        "0130": {"7E8": "41 30 FF"},
        "0131": {"7E8": "41 31 00 00"},
        # 010B supported but NO DATA; Mode 06, freeze frame and mode 09 all NO DATA
        "03": {"7E8": "43 00"},
        "07": {"7E8": "47 00"},
    },
}

# ------------------------------------------------------------------------------- CAN 29-bit, PCM (10) + TCM (18)
C29_PIDS = {0x01, 0x05, 0x0C, 0x0D, 0x10, 0x20, 0x21, 0x31, 0x40, 0x42}
CAN29 = {
    "protocol": "7",
    "volts": "12.5V",
    "replies": {
        "0100": {"10": sup(1, 0x00, C29_PIDS), "18": sup(1, 0x00, {0x01, 0x05})},
        "0120": {"10": sup(1, 0x20, C29_PIDS)},
        "0140": {"10": sup(1, 0x40, C29_PIDS)},
        "0101": {"10": "41 01 00 07 61 00", "18": "41 01 00 00 00 00"},
        "0102": {"10": "41 02 C1 00"},
        "0105": {"10": "41 05 7B", "18": "41 05 50"},
        "010C": {"10": "41 0C 0C 80"},
        "0110": {"10": "41 10 01 F4"},
        "0121": {"10": "41 21 00 00"},
        "0131": {"10": "41 31 12 34"},
        "0142": {"10": "41 42 2F A0"},
        **{k: {"10": v} for k, v in freeze("0C", "0C 80").items()},
        "0600": {"10": sup(6, 0x00, {0x01, 0x20}), "18": sup(6, 0x00, set())},
        "0620": {"10": sup(6, 0x20, {0x21})},
        "0601": {"10": m06("01 01 0A 0E 66 00 00 FF FF")},
        "0621": {"10": m06("21 80 01 00 05 00 00 00 0A", "21 81 24 00 00 00 00 00 00")},
        "0902": {"10": "49 02 01 " + ascii_hex(VIN)},
        "03": {"10": "43 00", "18": "43 00"},
        "07": {"10": "47 00", "18": "47 00"},
        "0A": {"10": "4A 00", "18": "4A 00"},
    },
}

# ------------------------------------------------------------------------------- ISO 9141-2 (non-CAN), PCM only
NC_PIDS = {0x01, 0x03, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x20, 0x21}


def _nc_vin():
    body = [0, 0, 0] + [ord(c) for c in VIN]
    return [
        "49 02 " + " ".join(f"{b:02X}" for b in [n + 1] + body[4 * n : 4 * n + 4]) for n in range(5)
    ]  # 3 pad bytes, then 4 VIN bytes a line


ISO9141 = {
    "protocol": "3",
    "volts": "13.9V",
    "replies": {
        "0100": {"10": sup(1, 0x00, NC_PIDS)},
        "0120": {"10": sup(1, 0x20, NC_PIDS)},
        "0101": {"10": "41 01 81 07 65 21"},
        "0102": {"10": "41 02 01 33"},
        "0103": {"10": "41 03 08 00"},
        "0105": {"10": "41 05 28"},
        "0106": {"10": "41 06 81"},
        "0107": {"10": "41 07 7E"},
        "010B": {"10": "41 0B 64"},
        "010C": {"10": "41 0C 0B B8"},
        "0121": {"10": "41 21 01 00"},
        **{k: {"10": v} for k, v in freeze("0C", "0B B8").items()},
        **{k: {"10": v} for k, v in freeze("05", "28").items()},
        "0600": {"10": "46 00 FF FF FF FF"},  # Mode 06 is read on CAN only: never asked here
        "0902": {"10": _nc_vin()},
        "03": {"10": "43 01 33 00 00 00 00"},
        "07": {"10": "47 00 00 00 00 00 00"},
    },
}

SCENARIOS = {
    "can11_spark": CAN11_SPARK,
    "can11_diesel": CAN11_DIESEL,
    "can29": CAN29,
    "iso9141": ISO9141,
}


# GM Class 2 (J1850 VPW) truck for ticket 39: made up, never a real truck's data. Not in SCENARIOS (its Class 2
# module and Mode 06 blocks are not in the .md round trip the golden scenarios check). The $3C VIN pieces spell no
# VIN on purpose (I, O and Q are never in a VIN).
GMT800_PIDS = [0x01, 0x03, 0x04, 0x05, 0x0B, 0x0C, 0x0D]
GMT800_END = "59 00 00 FF"  # a Class 2 code list ends with code 00 00, status FF
GMT800 = {
    "protocol": "2",
    "volts": "12.5V",
    "replies": {
        "0100": {"10": sup(1, 0x00, GMT800_PIDS)},
        "0101": {"10": "41 01 82 07 65 00"},
        "0103": {"10": "41 03 02 00"},
        "0104": {"10": "41 04 33"},
        "0105": {"10": "41 05 5A"},
        "010B": {"10": "41 0B 21"},
        "010C": {"10": "41 0C 0A 50"},
        "010D": {"10": "41 0D 00"},
        "03": {"10": "43 18 70 04 55 00 00"},  # P1870, P0455
        "07": {"10": "47 00 00 00 00 00 00"},
        "0602": {"10": ["46 02 04 00 50 01 00", "46 02 11 00 20 00 10"]},
        "0604": {"10": "46 04 20 0F 80 10 40"},
        "0607": {"10": "46 07 01 00 99"},  # cut short: skipped, kept in the raw replies
    },
    "modules": {
        "10": {
            "22194001": "62 19 40 7A",
            "22119F01": "62 11 9F 80",
            "22111001": "62 11 10 00 3C",
            "3C6D": "7C 6D 50",
            "3C01": "7C 01 " + ascii_hex("NOTAV"),
            "3C02": "7C 02 " + ascii_hex("INOQ00"),
            "3C03": "7C 03 " + ascii_hex("123456"),
            "3C04": "7C 04 00 BC 61 4E",
            "3C08": "7C 08 00 BC 61 4F",
            "3C0A": "7C 0A 00 BC 61 50",
            "19D2FF00": ["59 18 70 90", GMT800_END],  # P1870: lamp + history
        },
        "28": {"19D2FF00": ["59 42 65 92", "59 40 35 10", GMT800_END]},  # C0265 lamp+history+failing, C0035 history
        "40": {"19D2FF00": ["59 43 27 48", GMT800_END]},  # C0327 failed this key-on and since clear: pending
        "60": {"19D2FF00": [GMT800_END]},
        "99": {"19D2FF00": "7F 19 D2 FF 00 11"},
    },
}
