# The phone server: what `autodiag serve` answers

`autodiag serve` is a small web server that only reads. It follows the log of the running drive and answers two
questions as JSON: which gauges does this car have, and what do they read now. It never opens the adapter, sends
nothing to the car and writes nothing in the data home.

```
autodiag serve                        # http://127.0.0.1:8787 until Ctrl-C
autodiag serve --port 9000            # another port ([serve] port in config.toml sets it for good)
autodiag serve --once                 # print what /v1/live would answer now, and exit
autodiag serve --once gauges          # the same for /v1/gauges
autodiag serve --demo                 # a made-up car, for building an app with no car and no data home
```

It answers on the computer it runs on only (127.0.0.1). There is no login.

On a Raspberry Pi, `serve = true` under `[pi]` in `config.toml` and `autodiag pi install` keep it running from every
boot; `autodiag pi status` says whether it is up. `autodiag serve --once` checks the answer without a phone, whether or
not the service runs. `serve = false` and another install turn it off. To reach it from a phone, put Tailscale in front
of it. Steps for all of it, and how to undo each: [raspberry-pi.md](raspberry-pi.md#live-gauges-on-your-phone).

## GET /v1/live

Ask once every `poll_s` seconds.

```json
{
  "agreement": 1,
  "state": "live",
  "message": "Live",
  "poll_s": 1,
  "car": {"name": "2015-example-wagon"},
  "drive": {"id": "d-7f3a91c2", "elapsed_s": 734.2},
  "gauges_id": "g-51be02aa",
  "values": {
    "rpm": {"value": 1840.5, "age_s": 0.4, "seen": true},
    "module_V": {"value": null, "age_s": null, "seen": true},
    "iat_C": {"value": null, "age_s": null, "seen": false}
  }
}
```

| Field | Meaning |
| --- | --- |
| `agreement` | The version of this page, a whole number. It moves together with the `v1` in the address |
| `state` | See below |
| `message` | One plain sentence for the driver, also in `live`, where it starts with "Live" and stays short |
| `poll_s` | Seconds to wait before asking again |
| `car` | `name`: the car's folder name. `null` in `waiting` and `off` (which car the adapter is in isn't known before a drive starts), and during a drive while it isn't sure which car it is, like the first seconds before its VIN is read. It is a name only when it is sure, so save nothing per car while it is `null`. When the name comes, or goes, `gauges_id` changes too, and `drive.id` stays. Within one `drive.id` it never goes from one name to another |
| `drive` | `id` changes when a new drive starts, and when you correct which car the running one is of; `elapsed_s` is how long its log has run. `null` with no drive |
| `gauges_id` | Changes when the list of gauges changes, and whenever `car` does: ask `/v1/gauges` again. `null` when there is no list |
| `values` | One entry for every gauge in the list |
| `value` | The number in the log, never rounded. `null`: no reading, or none in the last 60 s. 0 is a real reading |
| `age_s` | Seconds since the value was read from the car. `null`: unknown |
| `seen` | `true` once the car has given this value in this drive |

| `state` | What is happening |
| --- | --- |
| `live` | The log grows and the car answers |
| `starting` | A drive runs and no reading has come yet |
| `no_answer` | The log grows, but nothing was read from the car for 5 s. Usually the key was turned off |
| `stalled` | The logger runs but wrote nothing for 5 s: adapter trouble |
| `waiting` | No drive. The key-on watcher (`autodiag drive auto`) runs and will start one |
| `off` | No drive, and nothing will start one |
| `error` | The server can't read its files. The reason is printed where `autodiag serve` runs |

While it isn't known which car it is, `live` has `car: null` and says so: "Live. I don't know this car yet. Answer after
the drive." The question is answered in autodiag, not in the app: `autodiag car file` (or the agent) takes the answer.

A value may look older than it is for a moment, after the server or the computer was asleep or very busy, and never
newer: the next rows put it right.

If the server starts in the middle of a drive, it stays on `starting` until the next row, since it can't know how old
the rows already in the log are. Each value is `null` until the car gives it again, up to about 10 s for the slowest;
`--once` waits that long. A log from an autodiag that didn't mark which values were read gives `age_s: null` for
all of them.

## GET /v1/gauges

The gauges of the running drive, in the order to offer them. With no drive: the last list the server saw, or an empty
one.

```json
{
  "agreement": 1,
  "gauges_id": "g-51be02aa",
  "car": {"name": "2015-example-wagon"},
  "gauges": [
    {"key": "rpm", "label": "Engine speed", "short": "RPM", "unit": "rpm", "kind": "number",
     "decimals": 0, "scale": [0, 8000], "old_after_s": 5},
    {"key": "dtc_mil", "label": "Check engine light", "short": "Light", "unit": null, "kind": "code",
     "codes": {"0": "Off", "1": "On"}, "old_after_s": 45}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `key` | The name used in `values`: the log's column |
| `label`, `short` | Names to show, long and for a small gauge |
| `unit` | `rpm`, `km/h`, `°C`, `%`, `V`, `kPa`, `Pa`, `g/s`, `°`, `s`, `mA`, `λ`, a make profile's own unit, or `null` |
| `kind` | `number`, or `code`: look the value up in `codes`, and show a value that isn't there as its number |
| `decimals` | How many to show. Not there for `code` |
| `scale` | The ends of a dial, for drawing only, never a safe range. `null`: none, and not there for `code` |
| `old_after_s` | Show a value older than this as no reading |

## Errors

Any other answer is `{"agreement": 1, "error", "cause", "fix"}`: 400 a request it can't read, 404 no such address, 405
not a GET, 500 a fault in the server. "No drive" is not an error: it is a state.

## What is never sent

The VIN or any part of it, folder paths, user names, file names, dates and times of day, notes. The car's folder name
is sent, so whatever you typed there shows in the app.

## The demo

`autodiag serve --demo` plays these scenes one after another, over and over, and prints which one is on.
`--scene NAME` stays on one. `autodiag serve --demo --once --scene NAME` prints one answer from it, at the point where
it shows what it is for, and exits (without `--scene`: `drive`; `no-reply` has no answer to print). The car is made up, and nothing touches an adapter.

A scene starts when the server does, not at the first request, and `--scene` doesn't start it again: `--scene
unknown-car` gives `car: null` for its first 20 s and the car's name from then on, so restart the server to see it again.
Without `--scene` the first one is `waiting`, and `unknown-car` comes after about 7 minutes.

| Scene | What it shows |
| --- | --- |
| `waiting` | No drive, and one starts at key on |
| `starting` | A drive just started, no reading yet |
| `drive` | A normal drive; intake air temperature never reports |
| `stopped` | Engine running, car standing still: speed is a real 0 |
| `gauge-stops` | System voltage stops partway, the rest carries on |
| `last-drive` | A second drive where system voltage, which worked on the first, never reports |
| `no-answer` | The car stops answering, as when the key is turned off |
| `stalled` | The log stops growing, as when the adapter has trouble |
| `off` | No drive, and nothing starts one by itself |
| `other-car` | A new drive on another car, with other gauges |
| `unknown-car` | It isn't known which car this is; 20 s later it is, in the same drive |
| `old-log` | A log from an older autodiag: ages unknown |
| `no-reply` | The server stops answering, as when the phone loses signal |
| `error` | The server can't read its files |
