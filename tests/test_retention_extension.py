"""Retention extension (hold) behaviour."""

import unittest
from datetime import datetime, timedelta

from preservation import (
    CleanupEvent,
    Evidence,
    EvidenceState,
    Incident,
    PreservationValidator,
    Reference,
    RetentionExtension,
    RetentionPolicy,
)

T0 = datetime(2026, 3, 1, 0, 0, 0)


def _objects():
    evidence = [Evidence("EV-9", "/sim/incident-x/db.log", T0)]
    incidents = [
        Incident("INC-X", opened_at=T0, closed_at=T0 + timedelta(days=5))
    ]
    policies = [RetentionPolicy("POL-X", "INC-X", retain_days=10, regulatory=True)]
    references = [Reference("INC-X", "EV-9", T0)]
    return evidence, incidents, policies, references


class RetentionExtensionTest(unittest.TestCase):
    def test_extension_pushes_retain_until(self):
        evidence, incidents, policies, references = _objects()
        ext = RetentionExtension(
            "EXT-1", "POL-X", extra_days=30,
            granted_at=T0 + timedelta(days=12), reason="regulator request",
        )
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], [], extensions=[ext]
        )
        # base horizon day 15; after extension (granted day 12) -> day 45
        self.assertEqual(
            validator.retain_until("EV-9", T0 + timedelta(days=20)),
            T0 + timedelta(days=45),
        )
        # before the extension is granted the old horizon applies
        self.assertEqual(
            validator.retain_until("EV-9", T0 + timedelta(days=11)),
            T0 + timedelta(days=15),
        )

    def test_extension_blocks_cleanup_that_would_be_mistaken(self):
        evidence, incidents, policies, references = _objects()
        ext = RetentionExtension(
            "EXT-1", "POL-X", extra_days=30,
            granted_at=T0 + timedelta(days=12), reason="regulator request",
        )
        # cleaner runs at day 20: beyond base horizon (day 15) but the
        # extension (granted day 12) moved the horizon to day 45.
        cleanup = [
            CleanupEvent(
                "CL-1", "EV-9", "INC-X", "cleaner-bot",
                T0 + timedelta(days=20), mode="time_only",
            )
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup,
            extensions=[ext],
        )
        report = validator.validate(now=T0 + timedelta(days=21))
        self.assertEqual(len(report.mistaken_deletions), 1)
        self.assertEqual(
            report.mistaken_deletions[0].retain_until, T0 + timedelta(days=45)
        )

    def test_extension_at_same_timestamp_as_cleanup_wins(self):
        evidence, incidents, policies, references = _objects()
        moment = T0 + timedelta(days=20)
        ext = RetentionExtension(
            "EXT-1", "POL-X", extra_days=30, granted_at=moment,
            reason="last-minute hold",
        )
        cleanup = [
            CleanupEvent("CL-1", "EV-9", "INC-X", "cleaner-bot", moment,
                         mode="time_only")
        ]
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], cleanup,
            extensions=[ext],
        )
        report = validator.validate(now=moment)
        # extension is applied before the cleanup at the same timestamp,
        # so the cleanup races an active hold and is a mistaken deletion
        self.assertEqual(len(report.mistaken_deletions), 1)
        self.assertEqual(report.recovery_order, ["EV-9"])

    def test_expired_state_before_extension_and_held_after(self):
        evidence, incidents, policies, references = _objects()
        ext = RetentionExtension(
            "EXT-1", "POL-X", extra_days=30,
            granted_at=T0 + timedelta(days=16), reason="hold",
        )
        validator = PreservationValidator(
            evidence, incidents, policies, references, [], [], extensions=[ext]
        )
        # at day 15.5 the base window (day 15) lapsed and no extension yet
        mid = T0 + timedelta(days=15, hours=12)
        report = validator.validate(now=mid)
        self.assertEqual(report.objects["EV-9"].state, EvidenceState.EXPIRED)
        # at day 20 the extension (granted day 16) is active -> retained
        report2 = validator.validate(now=T0 + timedelta(days=20))
        self.assertEqual(
            report2.objects["EV-9"].retain_until, T0 + timedelta(days=45)
        )


if __name__ == "__main__":
    unittest.main()
