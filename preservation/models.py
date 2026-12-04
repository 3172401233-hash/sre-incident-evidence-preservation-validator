"""Data model for the evidence preservation state machine.

Compatible with Python 3.8.2. All evidence paths are simulated.
"""

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


class EvidenceState(enum.Enum):
    """Lifecycle states of a preserved evidence object."""

    PRESERVED = "PRESERVED"  # inside retention window, must be kept
    EXPIRED = "EXPIRED"  # retention window ended, eligible for cleanup
    HELD = "HELD"  # retention extended (regulatory / legal hold)
    DELETED = "DELETED"  # removed by a cleanup event


@dataclass
class Evidence:
    """A preserved object (log bundle, screenshot, ...).

    ``path`` is a simulated path; no real file is touched.
    """

    evidence_id: str
    path: str
    created_at: datetime
    classification: int = 0  # higher means more sensitive


@dataclass
class Incident:
    incident_id: str
    opened_at: datetime
    closed_at: Optional[datetime] = None
    classification: int = 0

    @property
    def is_open(self):
        return self.closed_at is None


@dataclass
class RetentionPolicy:
    """Base retention rule bound to one incident."""

    policy_id: str
    incident_id: str
    retain_days: int
    regulatory: bool = False  # regulatory retention may not be cut short


@dataclass
class RetentionExtension:
    """Extends the retention of one policy (retention prolongation)."""

    extension_id: str
    policy_id: str
    extra_days: int
    granted_at: datetime
    reason: str = ""


@dataclass
class Reference:
    """An incident referencing an evidence object (many-to-many)."""

    incident_id: str
    evidence_id: str
    referenced_at: datetime


@dataclass
class AccessPermission:
    """Access grant of a subject to one evidence object."""

    subject: str
    evidence_id: str
    clearance: int  # subject clearance level
    valid_from: datetime
    valid_to: datetime


@dataclass
class CleanupEvent:
    """A cleaner attempt. ``mode='time_only'` reproduces the legacy
    cleaner that judges only by the expiry of its own incident and
    ignores references from other incidents."""

    event_id: str
    evidence_id: str
    incident_id: str
    actor: str
    timestamp: datetime
    mode: str = "time_only"  # or "reference_aware"


@dataclass
class MistakenDeletion:
    evidence_id: str
    path: str
    deleted_at: datetime
    deleted_by: str
    retain_until: Optional[datetime]  # None means indefinite (open incident)
    blocking_incidents: List[str] = field(default_factory=list)


@dataclass
class AccessViolation:
    kind: str  # retention_overflow | uncleared_subject | deleted_access
    subject: str
    evidence_id: str
    detail: str


@dataclass
class RaceConflict:
    kind: str  # duplicate_delete | delete_after_delete | concurrent_delete
    evidence_id: str
    event_id: str
    detail: str
