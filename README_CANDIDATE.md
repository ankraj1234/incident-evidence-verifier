# Plearun Verified Findings Engine

## What it does
This offline CLI reads an incident report and camera, officer-note, dispatch, and
bodycam evidence. It extracts atomic claims, applies conservative matching rules,
and emits only the required JSON findings. It never uses the report to calibrate
evidence and it never invents citations or quotations.

## Run
```text
python3 plearun_cli.py REPORT RECORDS_DIR
python3 plearun_cli.py reports/report_fictional_02.txt records > findings.json
```
Diagnostics go to stderr; stdout contains JSON only.

## Tests
```text
make test
python3 plearun_cli.py reports/report_fictional_02.txt records
```

## Pipeline
1. Load CSV/CP1252 JSON/VTT sources while retaining physical row or cue identity.
2. Parse timestamps without assuming UTC for naive values.
3. Extract claim spans and classify them by evidence type.
4. Match only direct, relevant evidence; use `conflict` only for directly
   comparable event records and keep ambiguous evidence `not_settled`.
5. Validate every decisive citation and exact raw quote before serialization.

## Three hardest decisions
- **Identity:** a speed or zero reading cannot prove the reported vehicle's value.
- **Timestamps:** this sample has too few independent shared events to estimate
  clock offsets, so cross-device timing is deliberately left unresolved.
- **Precision:** approximate report times use small, explicit tolerances, while
  unsupported locations, colours, route names, and lane counts remain uncheckable.
  The report's 911 time is minute-only; the verifier permits a 60-second
  difference, so 21:10:19 is 41 seconds before 21:11:00 and is treated as a
  match. This is a minute-precision tolerance, not strict nearest-minute
  rounding (which would round 21:10:19 to 21:10).

## Limitations
The system may miss natural-language variants and unusual claim structures. It
does not prove facts beyond the records, does not infer vehicle identity, and may
use `not_settled` for an arrival-time difference because the stop is approximate
and the clocks are not defensibly synchronized. A repeated officer statement is
not independent proof of a measured speed. The speed-limit record has no location
field, so it cannot establish the limit at this incident.

## What breaks first
Newly reordered CSV headers, embedded CSV newlines, malformed JSON events,
different VTT cue separators, and report language outside the supported templates
would need parser or extraction additions. The current pack cannot support a
reliable clock-offset estimate; repeated, independently identifiable shared events
would be needed before adding cross-device time comparisons.

## AI tools
Copilot SDK in VS Code was used to inspect the starter pack, implement the
offline pipeline and tests, diagnose failures, and draft this README. All final
code and findings were reviewed and validated locally.
