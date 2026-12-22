# Signal library files

The backend classifies detections against a JSON signal library. The shipped set lives in
`backend/ew_core/data/default_library.json` (17 notional, unclassified entries). Operators
supply their own with:

- `EW_LIBRARY=/path/to/library.json` at startup (replaces the shipped set), or
- `POST /api/library/import` with `{"library": <document or entry array>, "mode": "merge" | "replace"}`,
  which the console exposes under **Library > Import JSON**.

`GET /api/library/export` downloads the live library in the same format and
`GET /api/library/schema` returns the JSON Schema for the document.

## Format

```json
{
  "version": 1,
  "entries": [
    {
      "id": "FC-X",
      "name": "X-band fire control / tracking radar",
      "emitter_class": "fire_control_radar",
      "threat": "high",
      "freq_min_hz": 8.5e9,
      "freq_max_hz": 9.25e9,
      "pulsed": true,
      "pri_min_us": 40,  "pri_max_us": 450,
      "pw_min_us": 0.1,  "pw_max_us": 3,
      "bw_min_hz": null, "bw_max_hz": null,
      "notes": "High PRF, short pulse."
    }
  ]
}
```

A bare JSON array of entries is accepted too. Fields:

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Unique key; a merge import replaces the entry with the same id |
| `name` | yes | Shown in the console |
| `emitter_class` | yes | `surveillance_radar`, `navigation_radar`, `fire_control_radar`, `voice_comms`, `data_link`, `uas_control`, `uas_video`, `jammer`, `unknown` |
| `threat` | yes | `none`, `low`, `medium`, `high`, `critical` |
| `freq_min_hz`, `freq_max_hz` | yes | Hard gate: detections outside the band never match |
| `pulsed` | yes | `true` for pulsed emitters; PRI and PW ranges then score the match |
| `pri_min_us`, `pri_max_us` | pulsed only | Pulse repetition interval window, given together |
| `pw_min_us`, `pw_max_us` | pulsed only | Pulse width window, given together |
| `bw_min_hz`, `bw_max_hz` | no | Hard gates on measured occupied bandwidth (the -6 dB width) |
| `notes` | no | Free text |

Validation rejects duplicate ids, inverted ranges, pulse windows on continuous-wave entries
and half-specified windows. A file that fails validation changes nothing.

## Measurement limits worth knowing

Occupied bandwidth is measured to one receiver bin: 8.8 MHz at the full 30 MHz to 18 GHz
span, finer when tuned narrower. Put bandwidth boundaries between one and two bins of the
span the operators will use, as the shipped UAS entries do at 12 MHz, or they will not
separate reliably. PRI and PW come from the pulse-descriptor channel and are not bin-limited.

`example-import.json` in this directory shows an append, a new class member and an
override of a shipped id.
