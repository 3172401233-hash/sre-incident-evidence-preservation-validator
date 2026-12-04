"""Cleanup race conditions: duplicate deletes and delete/extend races."""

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
    RetentionExtension,
    RetentionPolicy,
)

T0 = datetime(2026, 6, 1, 0, 0, 0)


def _objects():
    evidence = [
        Evidence("EV-1", "/sim/i1/a.log", T0),
        Evidence("EV-2", "/sim/i1/b.log", T0),
    ]
    incidents = [
        Incident("INC-1", opened_at=T0, closed_at=T0 + timedelta(days=2)),
    ]
    policies = [RetentionPolicy("POL-1", "INC-1", retain_days=5)]
    references = [
        Reference("INC-1", "EV-1", T0),
        Reference("INC-1", "EV-2", T0),
    ]
    return evidence, incidents, policies, references


class CleanupRaceTest(unittest.TestCase):
    def test_duplicate_cleanup_loser_recorded_as_race_conflict(self):
        evidence, incidents, policies, references = _objects()
        moment = T0 + timedelta(days=10)  # window (day 7) expired
        cleanup = [
            CleanupEvent("CL-1", "EV-1", "INC-1", "cleaner-a", moment),
            CleanupEvent("CL-2", "EV-1", "INC-1", "cleaner-b",
                         moment + timedelta(seconds=1)),
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup
        )
        report = validator.validate(now=moment + timedelta(days=1))
        self.assertEqual(report.mistaken_deletions, [])
        self.assertEqual(len(report.race_conflicts), 1)
        conflict = report.race_conflicts[0]
        self.assertEqual(conflict.kind, "duplicate_delete")
        self.assertEqual(conflict.event_id, "CL-2")
        self.assertEqual(report.objects["EV-1"].state, EvidenceState.DELETED)

    def test_concurrent_cleanups_same_timestamp_deterministic(self):
        evidence, incidents, policies, references = _objects()
        moment = T0 + timedelta(days=10)
        cleanup = [
            CleanupEvent("CL-B", "EV-1", "INC-1", "cleaner-b", moment),
            CleanupEvent("CL-A", "EV-1", "INC-1", "cleaner-a", moment),
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup
        )
        report = validator.validate(now=moment)
        # deterministic: lowest event id wins, the other is the conflict
        self.assertEqual(len(report.race_conflicts), 1)
        self.assertEqual(report.race_conflicts[0].event_id, "CL-B")

    def test_delete_then_extension_does_not_resurrect_window(self):
        evidence, incidents, policies, references = _objects()
        # cleanup at day 10 (legitimate, window ended day 7);
        # extension granted at day 12 must not undo the deletion.
        cleanup = [
            CleanupEvent("CL-1", "EV-1", "INC-1", "cleaner-a",
                         T0 + timedelta(days=10))
        ]
        ext = RetentionExtension(
            "EXT-1", "POL-1", extra_days=30,
            granted_at=T0 + timedelta(days=12), reason="late hold",
        )
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup,
            extensions=[ext],
        )
        report = validator.validate(now=T0 + timedelta(days=13))
        self.assertEqual(report.mistaken_deletions, [])
        self.assertEqual(report.objects["EV-1"].state, EvidenceState.DELETED)

    def test_recovery_order_prioritises_shared_evidence(self):
        evidence = [
            Evidence("EV-S", "/sim/shared/screenshot.png", T0),
            Evidence("EV-P", "/sim/solo/private.log", T0),
        ]
        incidents = [
            Incident("INC-1", opened_at=T0, closed_at=T0 + timedelta(days=2)),
            Incident("INC-2", opened_at=T0, closed_at=T0 + timedelta(days=3)),
        ]
        policies = [
            RetentionPolicy("POL-1", "INC-1", retain_days=5),
            RetentionPolicy("POL-2", "INC-2", retain_days=60),
        ]
        references = [
            Reference("INC-1", "EV-S", T0),
            Reference("INC-2", "EV-S", T0),  # shared, retained until day 63
            Reference("INC-1", "EV-P", T0),  # solo, retained until day 7
        ]
        moment = T0 + timedelta(days=8)
        cleanup = [
            CleanupEvent("CL-1", "EV-S", "INC-1", "cleaner", moment),
            CleanupEvent("CL-2", "EV-P", "INC-1", "cleaner", moment),
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup
        )
        report = validator.validate(now=moment + timedelta(days=1))
        # EV-S is a mistaken deletion (INC-2 still retains it); EV-P is not
        self.assertEqual([m.evidence_id for m in report.mistaken_deletions], ["EV-S"])
        self.assertEqual(report.recovery_order, ["EV-S"])
        self.assertEqual(report.objects["EV-P"].state, EvidenceState.DELETED)

    def test_deleted_access_violation_reported(self):
        evidence, incidents, policies, references = _objects()
        moment = T0 + timedelta(days=10)
        cleanup = [CleanupEvent("CL-1", "EV-1", "INC-1", "cleaner-a", moment)]
        permissions = [
            AccessPermission(
                "auditor", "EV-1", clearance=0,
                valid_from=T0, valid_to=T0 + timedelta(days=30),
            )
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, permissions, cleanup
        )
        report = validator.validate(now=moment + timedelta(days=1))
        kinds = [v.kind for v in report.access_violations]
        self.assertIn("deleted_access", kinds)


if __name__ == "__main__":
    unittest.main()
