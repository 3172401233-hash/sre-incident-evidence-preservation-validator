"""Shared-evidence references across multiple incidents."""

import unittest
from datetime import datetime, timedelta

from preservation import (
    AccessPermission,
    CleanupEvent,
    Evidence,
    EvidenceState,
    Incident,
    PreservationValidator,
    Reference,
    RetentionPolicy,
)

T0 = datetime(2026, 1, 1, 0, 0, 0)


def _base_objects():
    # one shared screenshot referenced by two incidents
    evidence = [
        Evidence("EV-1", "/sim/incident-a/screenshot-01.png", T0, classification=1),
        Evidence("EV-2", "/sim/incident-a/app.log", T0, classification=0),
    ]
    incidents = [
        Incident("INC-A", opened_at=T0, closed_at=T0 + timedelta(days=10), classification=1),
        Incident("INC-B", opened_at=T0, closed_at=T0 + timedelta(days=40), classification=2),
    ]
    policies = [
        RetentionPolicy("POL-A", "INC-A", retain_days=30),
        RetentionPolicy("POL-B", "INC-B", retain_days=90),
    ]
    references = [
        Reference("INC-A", "EV-1", T0 + timedelta(days=1)),
        Reference("INC-B", "EV-1", T0 + timedelta(days=2)),  # shared evidence
        Reference("INC-A", "EV-2", T0 + timedelta(days=1)),
    ]
    return evidence, incidents, policies, references


class SharedReferenceTest(unittest.TestCase):
    def test_retain_until_is_max_across_incidents(self):
        evidence, incidents, policies, references = _base_objects()
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], []
        )
        now = T0 + timedelta(days=5)
        # INC-B horizon: day 40 + 90 = day 130; INC-A horizon: day 10 + 30 = day 40
        self.assertEqual(
            validator.retain_until("EV-1", now), T0 + timedelta(days=130)
        )
        self.assertEqual(
            validator.retain_until("EV-2", now), T0 + timedelta(days=40)
        )

    def test_open_incident_forces_indefinite_retention(self):
        evidence, incidents, policies, references = _base_objects()
        incidents[1].closed_at = None  # INC-B still open
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], []
        )
        self.assertIsNone(validator.retain_until("EV-1", T0 + timedelta(days=200)))

    def test_time_only_cleaner_deletes_shared_evidence_still_retained(self):
        evidence, incidents, policies, references = _base_objects()
        # INC-A expired at day 40; legacy cleaner deletes EV-1 at day 41,
        # but INC-B retains it until day 130 -> mistaken deletion.
        cleanup = [
            CleanupEvent(
                "CL-1", "EV-1", "INC-A", "cleaner-bot",
                T0 + timedelta(days=41), mode="time_only",
            )
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup
        )
        report = validator.validate(now=T0 + timedelta(days=42))
        self.assertEqual(len(report.mistaken_deletions), 1)
        mistaken = report.mistaken_deletions[0]
        self.assertEqual(mistaken.evidence_id, "EV-1")
        self.assertEqual(mistaken.blocking_incidents, ["INC-B"])
        self.assertEqual(mistaken.retain_until, T0 + timedelta(days=130))
        self.assertEqual(report.recovery_order, ["EV-1"])
        self.assertEqual(report.objects["EV-1"].state, EvidenceState.DELETED)

    def test_reference_aware_cleaner_backs_off(self):
        evidence, incidents, policies, references = _base_objects()
        cleanup = [
            CleanupEvent(
                "CL-1", "EV-1", "INC-A", "cleaner-bot",
                T0 + timedelta(days=41), mode="reference_aware",
            )
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup
        )
        report = validator.validate(now=T0 + timedelta(days=42))
        self.assertEqual(report.mistaken_deletions, [])
        self.assertEqual(report.objects["EV-1"].state, EvidenceState.PRESERVED)

    def test_legitimate_cleanup_after_all_windows_expire(self):
        evidence, incidents, policies, references = _base_objects()
        cleanup = [
            CleanupEvent(
                "CL-1", "EV-1", "INC-B", "cleaner-bot",
                T0 + timedelta(days=131), mode="time_only",
            )
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup
        )
        report = validator.validate(now=T0 + timedelta(days=132))
        self.assertEqual(report.mistaken_deletions, [])
        self.assertEqual(report.objects["EV-1"].state, EvidenceState.DELETED)

    def test_access_subjects_and_violations(self):
        evidence, incidents, policies, references = _base_objects()
        permissions = [
            # ok: cleared, inside window
            AccessPermission(
                "sre-oncall", "EV-1", clearance=2,
                valid_from=T0, valid_to=T0 + timedelta(days=100),
            ),
            # violation: valid_to day 200 > retain_until day 130
            AccessPermission(
                "auditor", "EV-1", clearance=3,
                valid_from=T0, valid_to=T0 + timedelta(days=200),
            ),
            # violation: clearance 1 < required 2 (INC-B classification)
            AccessPermission(
                "intern", "EV-1", clearance=1,
                valid_from=T0, valid_to=T0 + timedelta(days=10),
            ),
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, permissions, []
        )
        report = validator.validate(now=T0 + timedelta(days=5))
        self.assertEqual(
            report.objects["EV-1"].subjects, ["auditor", "intern", "sre-oncall"]
        )
        kinds = {(v.subject, v.kind) for v in report.access_violations}
        self.assertIn(("auditor", "retention_overflow"), kinds)
        self.assertIn(("intern", "uncleared_subject"), kinds)
        self.assertNotIn(("sre-oncall", "retention_overflow"), kinds)


if __name__ == "__main__":
    unittest.main()
