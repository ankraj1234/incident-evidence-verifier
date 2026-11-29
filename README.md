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
- **Precision:** hedged times ("about", "around", "~") allow a 60-second
  difference. An unhedged minute-level logged time must match either the
  truncated or nearest-rounded minute to count as a match. The dispatch event
  at 21:10:19 maps to 21:10 under both rules, so a report claim of 21:11 is
  `not_settled`, not `conflict`: the report's time source is unknown, and the
  clocks aren't known to be synchronized.
  Unsupported locations, colours, route names, and lane counts remain uncheckable.

## Citations
CSV citations use physical line numbers (including headers and preambles), VTT
citations use cue numbers, and dispatch citations use 1-based event indexes.
Quotes are exact source substrings and are validated before output.

## Limitations
The system may miss natural-language variants and unusual claim structures. It
does not prove facts beyond the records, does not infer vehicle identity, and may
use `not_settled` for an arrival-time difference because the stop is approximate
and the clocks are not defensibly synchronized. Timestamp disagreement across
unaligned sources is not enough to assert a conflict. A repeated officer statement
is not independent proof of a measured speed. The speed-limit record has no
location field, so it cannot establish the limit at this incident.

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
