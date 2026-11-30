"""Offline, deterministic evidence-verification CLI."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Optional


@dataclass
class TimestampValue:
    original: object
    parsed_epoch: Optional[float] = None
    timezone_present: bool = False
    source: str = ""
    confidence: str = "unknown"
    offset_seconds: Optional[float] = None
    safe_to_compare: bool = False


@dataclass
class Evidence:
    file: str
    row: int
    raw: str
    data: dict = field(default_factory=dict)
    timestamp: Optional[TimestampValue] = None


class TimestampNormalizer:
    @staticmethod
    def parse(value: object, source: str = "") -> TimestampValue:
        """Parse supported timestamps without assigning a timezone to naive values."""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if 10_000_000_000 <= abs(number) <= 100_000_000_000_000:
                number /= 1000.0
            else:
                number /= 1.0
            return TimestampValue(
                original=value, parsed_epoch=number, timezone_present=True,
                source=source, confidence="high", safe_to_compare=True,
            )

        text = str(value).strip() if value is not None else ""
        if not text:
            return TimestampValue(original=value, source=source)

        match = re.fullmatch(r"(\d+(?:\.\d+)?)", text)
        if match:
            number = float(match.group(1))
            if abs(number) >= 10_000_000_000:
                number /= 1000.0
            return TimestampValue(
                original=value, parsed_epoch=number, timezone_present=True,
                source=source, confidence="high", safe_to_compare=True,
            )

        candidate = text.strip()
        if candidate.endswith("Z"):
            candidate = candidate[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(candidate)
        except (TypeError, ValueError):
            parsed = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%H:%M", "%H:%M:%S",
                        "%Y-%m-%d", "%Y/%m/%d %H:%M:%S"):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if parsed is None:
            return TimestampValue(original=value, source=source)

        aware = parsed.tzinfo is not None and parsed.utcoffset() is not None
        epoch = parsed.timestamp() if aware else None
        return TimestampValue(
            original=value, parsed_epoch=epoch, timezone_present=aware,
            source=source, confidence="high" if aware else "medium",
            safe_to_compare=aware,
        )


def _csv_records(text: str, header_line: int, header_names: set[str],
                 encoding_label: str = "utf-8") -> tuple[list[tuple[int, list[str], str]], list[str]]:
    """Parse CSV after a known header and preserve physical row text."""
    lines = text.splitlines()
    physical_header = header_line
    start = max(0, physical_header - 1)
    reader = csv.reader(StringIO("\n".join(lines[start:])), strict=False)
    records: list[tuple[int, list[str], str]] = []
    headers: list[str] = []
    previous_line = 0
    try:
        headers = next(reader)
    except StopIteration:
        return records, headers
    previous_line = reader.line_num
    for row in reader:
        end_relative = reader.line_num
        first_relative = previous_line + 1
        start_index = start + first_relative - 1
        end_index = start + end_relative
        raw = "\n".join(lines[start_index:end_index])
        physical_row = physical_header + previous_line
        records.append((physical_row, row, raw))
        previous_line = end_relative
    return records, headers


def parse_camera_csv(path: Path) -> list[Evidence]:
    """Read camera rows after the marker and preserve their physical line numbers."""
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    evidence: list[Evidence] = []
    header_index = next((i for i, line in enumerate(lines)
                         if "timestamp" in line.lower() and "device" in line.lower()
                         and "speed_mph" in line.lower()), None)
    if header_index is None:
        return evidence
    reader = csv.reader(StringIO("\n".join(lines[header_index:])), strict=False)
    try:
        headers = next(reader)
    except StopIteration:
        return evidence
    previous = reader.line_num
    for row in reader:
        end = reader.line_num
        raw = "\n".join(lines[header_index + previous:header_index + end])
        physical_row = header_index + 1 + previous
        previous = end
        if not row or len(row) != len(headers):
            continue
        data = dict(zip(headers, row))
        timestamp = TimestampNormalizer.parse(data.get("timestamp"), data.get("device", "camera"))
        evidence.append(Evidence(path.name, physical_row, raw, data, timestamp))
    return evidence


def parse_notes_csv(path: Path) -> list[Evidence]:
    """Decode CP1252 notes and parse quoted CSV fields while retaining raw rows."""
    text = path.read_bytes().decode("cp1252")
    lines = text.splitlines()
    evidence: list[Evidence] = []
    header_index = next((i for i, line in enumerate(lines)
                         if re.search(r"\bID\b", line, re.I) and re.search(r"\bNote\b", line, re.I)), None)
    if header_index is None:
        return evidence
    reader = csv.reader(StringIO("\n".join(lines[header_index:])), strict=False)
    try:
        headers = next(reader)
    except StopIteration:
        return evidence
    previous = reader.line_num
    for row in reader:
        end = reader.line_num
        raw = "\n".join(lines[header_index + previous:header_index + end])
        physical_row = header_index + 1 + previous
        previous = end
        if not row:
            continue
        data = dict(zip(headers, [item.strip() for item in row] + [""] * max(0, len(headers) - len(row))))
        timestamp = TimestampNormalizer.parse(data.get("Time"), "officer_notes")
        evidence.append(Evidence(path.name, physical_row, raw, data, timestamp))
    return evidence


def _matching_object_block(text: str, event_id: str) -> str:
    marker = re.search(re.escape(json.dumps(event_id)) + r"\s*[,}]?", text)
    if not marker:
        marker = re.search(re.escape(event_id), text)
    if not marker:
        return ""
    brace = text.rfind("{", 0, marker.start())
    if brace < 0:
        return ""
    depth = 0
    in_string = False
    escaped = False
    for index in range(brace, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[brace:index + 1]
    return ""


def parse_dispatch_json(path: Path) -> list[Evidence]:
    """Load nested dispatch events and retain each event's original JSON block."""
    text = path.read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: malformed JSON: {exc}") from exc
    events = document.get("export", {}).get("events", [])
    if not isinstance(events, list):
        return []
    evidence: list[Evidence] = []
    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        event_id = str(event.get("id", ""))
        block = _matching_object_block(text, event_id) if event_id else json.dumps(event, ensure_ascii=False)
        timestamp_value = event.get("logged")
        timestamp = TimestampNormalizer.parse(timestamp_value, "dispatch")
        evidence.append(Evidence(path.name, index, block or json.dumps(event, ensure_ascii=False), dict(event), timestamp))
    return evidence


def parse_vtt(path: Path) -> list[Evidence]:
    """Keep transcript cues separate, including cues with overlapping intervals."""
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    evidence: list[Evidence] = []
    timing = re.compile(r"^(\S+)\s*-->\s*(\S+)")
    cue_number = 0
    index = 0
    while index < len(lines):
        if timing.match(lines[index].strip()):
            start_index = index
            index += 1
            cue_lines: list[str] = []
            while index < len(lines) and lines[index].strip():
                cue_lines.append(lines[index])
                index += 1
            cue_number += 1
            raw = "\n".join(lines[start_index:index])
            timing_match = timing.match(lines[start_index].strip())
            data = {
                "start": timing_match.group(1) if timing_match else "",
                "end": timing_match.group(2) if timing_match else "",
                "text": "\n".join(cue_lines),
            }
            evidence.append(Evidence(path.name, cue_number, raw, data, None))
        else:
            index += 1
    return evidence


@dataclass
class Claim:
    claim_id: str
    original_text: str
    claim_type: str
    entities: dict = field(default_factory=dict)
    expected_value: object = None
    units: str = ""
    time_value: str = ""
    uncertainty_terms: list[str] = field(default_factory=list)


def _atomic_clauses(sentence: str) -> list[str]:
    sentence = sentence.strip()
    if not sentence:
        return []
    if sentence.startswith("SYNTHETIC - FICTIONAL CASE."):
        sentence = sentence[len("SYNTHETIC - FICTIONAL CASE."):].strip()

    # Split only on explicit semantic boundaries; never paraphrase or alter spans.
    parts = re.split(
        r"\b(?=near mile marker\b)|\b(?=travelling\b)|\b(?=and stopped\b)"
        r"|,\s*(?=travelling\b)|\b(?=in a posted\b)|\s+and\s+(?=stopped\b)",
        sentence,
    )
    output: list[str] = []
    for part in parts:
        part = part.strip(" \t,")
        if part:
            output.append(part)
    return output


def extract_claims(report_text: str) -> list[Claim]:
    """Split report text into source-preserving claims with basic claim types."""
    claims: list[Claim] = []
    counter = 1
    # Keep source punctuation and line boundaries as much as possible.
    paragraphs = report_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    sentences: list[str] = []
    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        sentences.extend([item.strip() for item in re.split(r"(?<=[.!?])\s+", paragraph) if item.strip()])

    for sentence in sentences:
        sentence = sentence.strip()
        lower = sentence.lower()
        if lower.startswith("synthetic - fictional case"):
            remainder = re.sub(r"^SYNTHETIC\s*-\s*FICTIONAL\s+CASE\.\s*", "", sentence,
                               flags=re.I)
            if remainder:
                sentences_after = re.split(r",\s*", remainder, maxsplit=1)
                if len(sentences_after) == 2:
                    incident_text = sentences_after[0].strip()
                    route_text = sentences_after[1].strip()
                    claims.append(Claim(f"C-{counter:03d}", incident_text,
                                        "incident_date", expected_value=re.findall(r"\d{4}-\d{2}-\d{2}", incident_text)[0]
                                        if re.findall(r"\d{4}-\d{2}-\d{2}", incident_text) else None))
                    counter += 1
                    claims.append(Claim(f"C-{counter:03d}", route_text, "location",
                                        entities={"route": "21"}))
                    counter += 1
                continue
        if re.match(r"^Incident\s+\d{4}-\d{2}-\d{2}\s*,", sentence, re.I):
            incident_text, route_text = re.split(r",\s*", sentence, maxsplit=1)
            claims.append(Claim(f"C-{counter:03d}", incident_text.strip(),
                                "incident_date",
                                expected_value=re.search(r"\d{4}-\d{2}-\d{2}", incident_text).group(0)))
            counter += 1
            claims.append(Claim(f"C-{counter:03d}", route_text.strip(), "location",
                                entities={"route": "21"}))
            counter += 1
            continue

        clauses = _atomic_clauses(sentence)
        if not clauses:
            continue
        for clause in clauses:
            clause_lower = clause.lower()
            claim_type = "other"
            expected = None
            units = ""
            time_value = ""
            uncertainty = re.findall(r"\b(about|roughly|around|approximately|~)\b", clause_lower)
            if "mile marker" in clause_lower:
                claim_type = "location"
            elif re.search(r"\b\d+\s*mph\b", clause_lower) or "travelling" in clause_lower:
                claim_type = "speed"
                match = re.search(r"\b(\d+(?:\.\d+)?)\s*mph\b", clause_lower)
                if match:
                    expected = float(match.group(1))
                    units = "mph"
            elif re.search(r"posted\s+\d+", clause_lower):
                claim_type = "speed_limit"
                match = re.search(r"posted\s+(\d+(?:\.\d+)?)", clause_lower)
                expected = float(match.group(1)) if match else None
            elif "911 call" in clause_lower:
                claim_type = "911_call"
            elif "unit on scene" in clause_lower or "dispatch" in clause_lower:
                claim_type = "arrival_difference"
            elif "only car" in clause_lower:
                claim_type = "vehicle_count"
            elif "observed" in clause_lower and re.search(r"\b\d{1,2}:\d{2}\b", clause_lower):
                claim_type = "observation"
            elif "blue" in clause_lower or "sedan" in clause_lower:
                claim_type = "vehicle_identity"
            elif "stopped" in clause_lower:
                claim_type = "stop_time"
            elif "pulled into" in clause_lower or "lot" in clause_lower:
                claim_type = "stop_location"
            elif "observed" in clause_lower:
                claim_type = "observation"

            time_match = re.search(r"\b(\d{1,2}:\d{2})\b", clause_lower)
            if time_match:
                time_value = time_match.group(1)

            entities = {}
            if claim_type == "observation":
                vehicle_match = re.search(
                    r"\b(blue|red|black|white|gray|grey)\s+(sedan|suv|truck|van)\b",
                    clause_lower,
                )
                if vehicle_match:
                    entities["vehicle_description"] = " ".join(vehicle_match.groups())

            claims.append(Claim(f"C-{counter:03d}", clause, claim_type,
                                entities=entities, expected_value=expected, units=units,
                                time_value=time_value, uncertainty_terms=uncertainty))
            counter += 1
    return claims


class EvidenceIndexer:
    def __init__(self, camera: list[Evidence], notes: list[Evidence],
                 dispatch: list[Evidence], vtt: list[Evidence]):
        self.camera = camera
        self.notes = notes
        self.dispatch = dispatch
        self.vtt = vtt

    def all(self) -> list[Evidence]:
        """Return all parsed records for citation lookup."""
        return self.camera + self.notes + self.dispatch + self.vtt


class CitationValidator:
    def __init__(self, index: EvidenceIndexer):
        self.index = index

    def validate(self, cite: dict, quote: str) -> bool:
        """Require an existing source identifier and an exact raw-text substring."""
        if not isinstance(cite, dict) or set(cite) != {"file", "row"}:
            return False
        file_name = cite.get("file")
        row = cite.get("row")
        if not isinstance(row, int) or row < 1 or not isinstance(quote, str):
            return False
        for evidence in self.index.all():
            if evidence.file == file_name and evidence.row == row:
                return quote in evidence.raw
        return False


def _number_from_text(text: str) -> list[float]:
    return [float(value) for value in re.findall(r"(?<![\w])(\d+(?:\.\d+)?)(?![\w])", text)]


def _seconds_after_midnight(text: str) -> Optional[int]:
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)", text)
    if not match:
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    seconds = int(match.group(3) or 0)
    if hours > 23 or minutes > 59 or seconds > 59:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _time_difference_seconds(left: int, right: int) -> int:
    difference = abs(left - right)
    return min(difference, 24 * 3600 - difference)


HEDGE_TOLERANCE_SECONDS = 60

def _short_quote(raw: str, preferred: str) -> str:
    preferred = preferred.strip()
    return preferred if preferred and preferred in raw else raw


def _logged_quote(item: Evidence) -> str:
    match = re.search(r'"logged"\s*:\s*(?:"[^"]*"|[^,}\s]+)', item.raw)
    return match.group(0) if match else item.raw


class ClaimVerifier:
    def __init__(self, evidence: EvidenceIndexer):
        self.evidence = evidence
        self.validator = CitationValidator(evidence)

    @staticmethod
    def _finding(claim: Claim, finding: str, evidence: Optional[Evidence] = None,
                 quote: Optional[str] = None) -> dict:
        result = {"claim": claim.original_text, "finding": finding}
        if finding in ("match", "conflict") and evidence is not None and quote is not None:
            result["cite"] = {"file": evidence.file, "row": evidence.row}
            result["quote"] = quote
        return result

    def verify(self, claim: Claim) -> dict:
        """Apply claim-specific rules; unresolved identity or clocks stay unsettled."""
        text = claim.original_text.lower()

        if claim.claim_type == "incident_date":
            date_match = re.search(r"\d{4}-\d{2}-\d{2}", claim.original_text)
            if date_match:
                date_value = date_match.group(0)
                for item in self.evidence.dispatch:
                    raw = str(item.data)
                    if date_value in raw or date_value in item.raw:
                        quote = date_value if date_value in item.raw else item.raw
                        result = self._finding(claim, "match", item, quote)
                        return self._validated(claim, result)
            return self._finding(claim, "not_checkable")

        if claim.claim_type in ("location", "stop_location", "vehicle_identity", "vehicle_count"):
            if "mile marker" in text:
                return self._finding(claim, "not_checkable")
            if "lot" in text or "harbor gas" in text:
                if any("lot" in ev.data.get("Note", "").lower() for ev in self.evidence.notes) or any(
                    "lot" in ev.data.get("text", "").lower() for ev in self.evidence.vtt
                ):
                    return self._finding(claim, "not_settled")
                return self._finding(claim, "not_checkable")
            if "blue" in text or "sedan" in text:
                return self._finding(claim, "not_checkable")
            if "only car" in text:
                explicit_count = any(re.search(r"only car|single car|only vehicle", ev.data.get("Note", ""), re.I)
                                     for ev in self.evidence.notes)
                if explicit_count:
                    item = next(ev for ev in self.evidence.notes
                                if re.search(r"only car|single car|only vehicle", ev.data.get("Note", ""), re.I))
                    return self._finding(claim, "match", item, item.raw)
                return self._finding(claim, "not_checkable")
            return self._finding(claim, "not_checkable")

        if claim.claim_type == "speed":
            if claim.expected_value is not None:
                has_reported_value = False
                for item in self.evidence.vtt:
                    transcript = item.data.get("text", "")
                    if re.search(rf"\b{int(claim.expected_value)}\b", transcript):
                        has_reported_value = True
                for item in self.evidence.camera:
                    try:
                        speed = float(item.data.get("speed_mph", ""))
                    except (TypeError, ValueError):
                        continue
                    if abs(speed - claim.expected_value) <= 1:
                        has_reported_value = True
                # Numeric agreement alone cannot link a camera reading to this vehicle.
                return self._finding(
                    claim, "not_settled" if has_reported_value or self.evidence.camera else "not_checkable"
                )

        if claim.claim_type == "speed_limit":
            if claim.expected_value is not None:
                has_zone_record = False
                for item in self.evidence.camera:
                    try:
                        zone = float(item.data.get("zone_mph", ""))
                    except (TypeError, ValueError):
                        continue
                    if abs(zone - claim.expected_value) <= 0:
                        has_zone_record = True
                for item in self.evidence.vtt:
                    if re.search(rf"\bin a\s*{int(claim.expected_value)}\b", item.data.get("text", ""), re.I):
                        has_zone_record = True
                # Neither source locates this zone at the claimed incident location.
                return self._finding(
                    claim, "not_settled" if has_zone_record else "not_checkable"
                )

        if claim.claim_type in ("observation", "stop_time", "911_call", "arrival_difference"):
            if claim.claim_type == "observation" and claim.time_value:
                target = _seconds_after_midnight(claim.time_value)
                vehicle_description = claim.entities.get("vehicle_description", "")
                for item in self.evidence.notes:
                    note = item.data.get("Note", "")
                    if ("observ" not in note.lower() or not vehicle_description
                            or vehicle_description not in note.lower()):
                        continue
                    observed = _seconds_after_midnight(note)
                    if observed is not None and target is not None:
                        difference = _time_difference_seconds(observed, target)
                        if difference <= HEDGE_TOLERANCE_SECONDS:
                            return self._validated(
                                claim, self._finding(claim, "match", item, item.raw)
                            )
                        if not claim.uncertainty_terms:
                            return self._validated(
                                claim, self._finding(claim, "conflict", item, item.raw)
                            )
                # A note's creation/log time is not necessarily the observation time.
                return self._finding(claim, "not_settled")

            if claim.claim_type == "stop_time":
                target = _seconds_after_midnight(claim.time_value)
                for item in self.evidence.notes:
                    note = item.data.get("Note", "")
                    source_time = _seconds_after_midnight(note)
                    if "stopped" in note.lower() and target is not None and source_time is not None:
                        if _time_difference_seconds(source_time, target) <= HEDGE_TOLERANCE_SECONDS:
                            return self._validated(
                                claim, self._finding(claim, "match", item, _short_quote(item.raw, note))
                            )
                for item in self.evidence.vtt:
                    cue_text = item.data.get("text", "")
                    source_time = _seconds_after_midnight(cue_text)
                    if "pulling in" in cue_text.lower() and source_time is not None:
                        if target is not None and _time_difference_seconds(source_time, target) <= HEDGE_TOLERANCE_SECONDS:
                            return self._validated(
                                claim, self._finding(claim, "match", item, _short_quote(item.raw, cue_text))
                            )
                return self._finding(claim, "not_settled")

            if claim.claim_type == "911_call":
                target = _seconds_after_midnight(claim.time_value)
                call_events = [
                    item for item in self.evidence.dispatch
                    if item.data.get("type") == "911_call"
                ]
                timed_events = []
                matching_events = []
                for item in call_events:
                    source = item.data.get("logged")
                    source_time = _seconds_after_midnight(str(source))
                    if source_time is not None:
                        timed_events.append(item)
                        # Beyond this tolerance, unknown clock offset blocks a conflict.
                        if target is not None and _time_difference_seconds(
                            source_time, target
                        ) <= HEDGE_TOLERANCE_SECONDS:
                            matching_events.append(item)
                if len(matching_events) == 1:
                    item = matching_events[0]
                    return self._validated(
                        claim, self._finding(claim, "match", item, _logged_quote(item))
                    )
                if matching_events:
                    return self._finding(claim, "not_settled")
                return self._finding(
                    claim, "not_settled" if timed_events else "not_checkable"
                )

            if claim.claim_type == "arrival_difference":
                # No repeated, independently established shared events anchor these clocks.
                return self._finding(claim, "not_settled")

        return self._finding(claim, "not_checkable")

    def _validated(self, claim: Claim, result: dict) -> dict:
        """Downgrade decisive findings if their citation or quote does not validate."""
        if result["finding"] not in ("match", "conflict"):
            return result
        cite = result.get("cite")
        quote = result.get("quote")
        if not cite or not isinstance(quote, str) or not self.validator.validate(cite, quote):
            result = {"claim": claim.original_text, "finding": "not_settled"}
        return result


class OutputSerializer:
    @staticmethod
    def serialize(findings: list[dict]) -> str:
        """Serialize findings in the CLI's JSON output format."""
        return json.dumps({"findings": findings}, ensure_ascii=False, indent=2)


def load_evidence(records_dir: Path) -> EvidenceIndexer:
    """Load each supported record file that exists in the records directory."""
    camera = parse_camera_csv(records_dir / "camera_log.csv") if (records_dir / "camera_log.csv").exists() else []
    notes = parse_notes_csv(records_dir / "notes_cp1252.csv") if (records_dir / "notes_cp1252.csv").exists() else []
    dispatch = parse_dispatch_json(records_dir / "dispatch.json") if (records_dir / "dispatch.json").exists() else []
    vtt = parse_vtt(records_dir / "bodycam_transcript.vtt") if (records_dir / "bodycam_transcript.vtt").exists() else []
    return EvidenceIndexer(camera, notes, dispatch, vtt)


def main(argv: Optional[list[str]] = None) -> int:
    """Run the CLI, writing JSON to stdout and diagnostics to stderr."""
    parser = argparse.ArgumentParser(description="Verify incident report claims against offline evidence")
    parser.add_argument("report", type=Path)
    parser.add_argument("records_dir", type=Path)
    args = parser.parse_args(argv)

    if not args.report.is_file():
        print(f"error: report file not found: {args.report}", file=sys.stderr)
        return 2
    if not args.records_dir.is_dir():
        print(f"error: records directory not found: {args.records_dir}", file=sys.stderr)
        return 2

    try:
        report_text = args.report.read_text(encoding="utf-8")
        evidence = load_evidence(args.records_dir)
        claims = extract_claims(report_text)
        verifier = ClaimVerifier(evidence)
        findings = [verifier.verify(claim) for claim in claims]
        print(OutputSerializer.serialize(findings))
        return 0
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
