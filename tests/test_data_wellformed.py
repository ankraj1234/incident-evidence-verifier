import csv, json, unittest, os
import tempfile
from pathlib import Path
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from plearun_cli import (
    TimestampNormalizer, parse_camera_csv, parse_notes_csv,
    parse_dispatch_json, parse_vtt, extract_claims,
    Evidence, EvidenceIndexer, CitationValidator, ClaimVerifier,
)

class SampleData(unittest.TestCase):
    def test_camera_log_has_marker_and_header(self):
        raw = open(os.path.join(ROOT, "records/camera_log.csv"), encoding="utf-8-sig").read().splitlines()
        self.assertTrue(raw[0].startswith("#PLEARUN"))
        self.assertEqual(raw[1], "timestamp,device,speed_mph,zone_mph")
    def test_dispatch_json_parses(self):
        json.load(open(os.path.join(ROOT, "records/dispatch.json")))
    def test_notes_decode_as_cp1252(self):
        open(os.path.join(ROOT, "records/notes_cp1252.csv"), "rb").read().decode("cp1252")
    def test_transcript_is_webvtt(self):
        self.assertTrue(open(os.path.join(ROOT, "records/bodycam_transcript.vtt")).read().startswith("WEBVTT"))

    def test_camera_marker_header_and_physical_rows(self):
        evidence = parse_camera_csv(Path(os.path.join(ROOT, "records/camera_log.csv")))
        self.assertGreater(len(evidence), 20)
        self.assertTrue(all(ev.row >= 3 for ev in evidence))
        self.assertTrue(all(ev.raw in open(os.path.join(ROOT, "records/camera_log.csv"), encoding="utf-8-sig").read() for ev in evidence))

    def test_notes_cp1252_and_quotes(self):
        evidence = parse_notes_csv(Path(os.path.join(ROOT, "records/notes_cp1252.csv")))
        self.assertEqual(len(evidence), 3)
        self.assertIn("Stopped at lot", evidence[2].raw)

    def test_dispatch_nested_events_and_timestamps(self):
        evidence = parse_dispatch_json(Path(os.path.join(ROOT, "records/dispatch.json")))
        self.assertEqual([ev.row for ev in evidence], [1, 2, 3])
        self.assertEqual(evidence[0].data["type"], "911_call")
        self.assertTrue(evidence[1].timestamp.timezone_present)
        self.assertTrue(evidence[2].timestamp.safe_to_compare)

    def test_vtt_overlapping_cues(self):
        evidence = parse_vtt(Path(os.path.join(ROOT, "records/bodycam_transcript.vtt")))
        self.assertEqual(len(evidence), 3)
        self.assertEqual(evidence[0].row, 1)
        self.assertEqual(evidence[1].row, 2)

    def test_timestamp_formats_and_naive_safety(self):
        aware = TimestampNormalizer.parse("2026-03-02T21:05:06-05:00")
        naive = TimestampNormalizer.parse("2026-03-02 21:10:19")
        epoch = TimestampNormalizer.parse(1772503638000)
        self.assertTrue(aware.safe_to_compare)
        self.assertFalse(naive.safe_to_compare)
        self.assertTrue(epoch.safe_to_compare)

    def test_claim_extraction_preserves_report_spans(self):
        text = "Incident 2026-03-02, Route 21 corridor.\nThe driver stopped around 21:16."
        claims = extract_claims(text)
        self.assertIn("Incident 2026-03-02", [c.original_text for c in claims])
        self.assertIn("Route 21 corridor.", [c.original_text for c in claims])

    def test_citation_validator_rejects_incorrect_quote(self):
        camera = parse_camera_csv(Path(os.path.join(ROOT, "records/camera_log.csv")))
        index = EvidenceIndexer(camera, [], [], [])
        validator = CitationValidator(index)
        self.assertTrue(validator.validate({"file": "camera_log.csv", "row": camera[0].row}, camera[0].raw))
        self.assertFalse(validator.validate({"file": "camera_log.csv", "row": 999}, camera[0].raw))
        self.assertFalse(validator.validate({"file": "camera_log.csv", "row": camera[0].row}, "invented text"))

    def test_observation_claim_keeps_time_and_event_together(self):
        claims = extract_claims(
            "Officer Lee first observed the blue sedan at about 21:14 near mile marker 4."
        )
        self.assertEqual(claims[0].original_text,
                         "Officer Lee first observed the blue sedan at about 21:14")
        self.assertEqual(claims[0].claim_type, "observation")
        self.assertEqual(claims[0].time_value, "21:14")
        self.assertEqual(claims[0].entities["vehicle_description"], "blue sedan")

    def test_observation_note_creation_time_does_not_confirm_event_time(self):
        records = Path(os.path.join(ROOT, "records"))
        index = EvidenceIndexer(
            parse_camera_csv(records / "camera_log.csv"),
            parse_notes_csv(records / "notes_cp1252.csv"),
            parse_dispatch_json(records / "dispatch.json"),
            parse_vtt(records / "bodycam_transcript.vtt"),
        )
        claim = extract_claims(
            "Officer Lee first observed the blue sedan at about 21:14."
        )[0]
        result = ClaimVerifier(index).verify(claim)
        self.assertEqual(result["finding"], "not_settled")
        self.assertNotIn("cite", result)

    def test_speed_and_speed_limit_need_vehicle_and_location_link(self):
        records = Path(os.path.join(ROOT, "records"))
        index = EvidenceIndexer(
            parse_camera_csv(records / "camera_log.csv"), [],
            parse_dispatch_json(records / "dispatch.json"),
            parse_vtt(records / "bodycam_transcript.vtt"),
        )
        claims = extract_claims("Travelling 58 mph in a posted 45 zone.")
        findings = [ClaimVerifier(index).verify(claim) for claim in claims]
        self.assertEqual([finding["finding"] for finding in findings],
                         ["not_settled", "not_settled"])

    def test_unaligned_dispatch_timestamp_mismatch_is_not_settled(self):
        raw = '{"id":"D-1","type":"911_call","logged":"2026-03-02 21:10:19"}'
        event = Evidence(
            "dispatch.json", 1, raw,
            {"id": "D-1", "type": "911_call", "logged": "2026-03-02 21:10:19"},
            TimestampNormalizer.parse("2026-03-02 21:10:19", "dispatch"),
        )
        index = EvidenceIndexer([], [], [event], [])
        claim = extract_claims("A 911 call was logged at 21:15.")[0]
        result = ClaimVerifier(index).verify(claim)
        self.assertEqual(result["finding"], "not_settled")
        self.assertNotIn("cite", result)
        self.assertNotIn("quote", result)

    def test_multiple_dispatch_calls_do_not_create_false_conflict(self):
        events = [
            Evidence("dispatch.json", row, raw,
                     {"id": f"D-{row}", "type": "911_call", "logged": logged},
                     TimestampNormalizer.parse(logged, "dispatch"))
            for row, raw, logged in (
                (1, '{"id":"D-1","type":"911_call","logged":"21:05"}', "21:05"),
                (2, '{"id":"D-2","type":"911_call","logged":"21:25"}', "21:25"),
            )
        ]
        claim = extract_claims("A 911 call was logged at 21:15.")[0]
        result = ClaimVerifier(EvidenceIndexer([], [], events, [])).verify(claim)
        self.assertEqual(result["finding"], "not_settled")

    def test_911_timestamp_uses_one_minute_tolerance(self):
        records = Path(os.path.join(ROOT, "records"))
        index = EvidenceIndexer(
            [], [], parse_dispatch_json(records / "dispatch.json"), []
        )
        verifier = ClaimVerifier(index)
        within_tolerance = extract_claims(
            "A 911 call reporting the incident was logged at 21:11."
        )[0]
        result = verifier.verify(within_tolerance)
        self.assertEqual(result["finding"], "match")
        self.assertEqual(result["quote"], '"logged": "2026-03-02 21:10:19"')
        outside_tolerance = extract_claims(
            "A 911 call reporting the incident was logged at 21:12."
        )[0]
        result = verifier.verify(outside_tolerance)
        self.assertEqual(result["finding"], "not_settled")
        self.assertNotIn("cite", result)
        self.assertNotIn("quote", result)
        exact_minute_claim = extract_claims("A 911 call was logged at 21:10.")[0]
        self.assertEqual(verifier.verify(exact_minute_claim)["finding"], "match")

    def test_911_iso_timestamp_after_t_is_parsed(self):
        raw = '{"id":"D-2","type":"911_call","logged":"2026-03-02T21:17:19-05:00"}'
        event = Evidence(
            "dispatch.json", 1, raw,
            {"id": "D-2", "type": "911_call", "logged": "2026-03-02T21:17:19-05:00"},
            TimestampNormalizer.parse("2026-03-02T21:17:19-05:00", "dispatch"),
        )
        claim = extract_claims("A 911 call was logged at 21:17.")[0]
        result = ClaimVerifier(EvidenceIndexer([], [], [event], [])).verify(claim)
        self.assertEqual(result["finding"], "match")
        self.assertEqual(result["quote"], '"logged":"2026-03-02T21:17:19-05:00"')

    def test_decisive_stop_quote_is_short_and_exact(self):
        records = Path(os.path.join(ROOT, "records"))
        index = EvidenceIndexer(
            [], parse_notes_csv(records / "notes_cp1252.csv"), [], []
        )
        claim = extract_claims("The driver stopped around 21:16.")[0]
        result = ClaimVerifier(index).verify(claim)
        self.assertEqual(result["finding"], "match")
        self.assertEqual(result["quote"], "Stopped at lot ~21:16")
        self.assertTrue(CitationValidator(index).validate(result["cite"], result["quote"]))

if __name__ == "__main__":
    unittest.main()
