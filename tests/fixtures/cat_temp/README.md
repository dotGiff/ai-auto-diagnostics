# Catalyst temp captures

Replies from real PCMs to `autodiag cat-temp`: are catalyst temps 3C (bank 1) and 3D (bank 2) one shared value,
or does the logger mix them up? `tests/test_cat_temp.py` (RealCapture) runs on every `*.txt` here.

## Adding one

At the car, engine warm (coolant 85 C or more), idling, outdoors, no logger running:

```
autodiag cat-temp --vehicle <name>
```

It sends only read-only requests (`ATH1`, `0100`, `0105`, then 3 rounds of `013C`, `013D`, `013C3D`) and saves
only the replies, one `<request>: ['<reply line>', ...]` per line, to `<vehicle>/scans/<date>_cat_temp_capture.txt`.
Copy that file here as `<make>-<model>-<year>.txt`. It must not hold a VIN, a port name or an adapter serial
(a test checks the last two; the personal-data check covers the rest).

Re-read a saved file any time: `autodiag cat-temp --verdict <file>`.

## Files

- `ford-pcm-idle.txt`: warm idle, 3 rounds. Verdict `car` (one shared PCM value for both banks).
