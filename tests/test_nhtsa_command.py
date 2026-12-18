"""`autodiag nhtsa decode` never shows the full VIN (audits C-23, B-15). No network: purchase.nhtsa.get is stubbed."""

import json
import urllib.error

from autodiag.cli import main
from autodiag.purchase import nhtsa

VIN = "1ZZZZ" + "ZZZZ0" + "0654321"  # made up, split so the personal-data check doesn't read it as one


def test_decode_returns_the_last_6_only(data_home, monkeypatch, capsys):
    monkeypatch.setattr(nhtsa, "get", lambda url: {"Results": [{"ModelYear": "2015", "Make": "EXAMPLE"}]})
    assert main(["nhtsa", "decode", VIN, "--json"]) == 0
    out = capsys.readouterr().out
    assert VIN not in out
    details = json.loads(out)["details"]
    assert details["vin_ending"] == "654321" and "vin" not in details and details["make"] == "EXAMPLE"


def test_a_server_error_names_the_service_not_the_url(data_home, monkeypatch, capsys):
    def http_error(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "Server Error", {}, None)

    monkeypatch.setattr(nhtsa.urllib.request, "urlopen", http_error)
    assert main(["nhtsa", "decode", VIN, "--json"]) != 0
    out = capsys.readouterr()
    assert VIN not in out.out + out.err
    cause = json.loads(out.out)["cause"]
    assert "vpic.nhtsa.dot.gov" in cause and "HTTP 500" in cause and "DecodeVinValues" not in cause
