"""Per-evidence preservation state machine.

States: PRESERVED -> EXPIRED -> DELETED, with EXPIRED -> HELD on
retention extension and HELD -> EXPIRED once the extension lapses.
DELETED is terminal unless a restore is requested by the validator.
"""

from datetime import datetime
from typing import Optional

from .models import EvidenceState


class IllegalTransition(Exception):
    pass


# Allowed transitions of the state machine.
_TRANSITIONS = {
    EvidenceState.PRESERVED: {
        EvidenceState.EXPIRED,
        EvidenceState.HELD,
        EvidenceState.DELETED,  # only via mistaken deletion; flagged upstream
    },
    EvidenceState.EXPIRED: {
        EvidenceState.PRESERVED,  # a new reference re-opens the window
        EvidenceState.HELD,  # retention extension arrives
        EvidenceState.DELETED,  # legitimate cleanup
    },
    EvidenceState.HELD: {
        EvidenceState.EXPIRED,  # extension lapsed
        EvidenceState.PRESERVED,  # new reference re-opens the window
        EvidenceState.DELETED,  # only via mistaken deletion
    },
    EvidenceState.DELETED: {
        EvidenceState.PRESERVED,  # restored after mistaken deletion
    },
}


class EvidenceStateMachine:
    """Tracks the state of one evidence object over time."""

    def __init__(self, evidence_id, initial=EvidenceState.PRESERVED):
        self.evidence_id = evidence_id
        self.state = initial
        self.history = [(None, initial, None)]  # (from, to, at)

    def can_transition(self, target):
        return target in _TRANSITIONS[self.state]

    def transition(self, target, at=None):
        # type: (EvidenceState, Optional[datetime]) -> EvidenceState
        if not self.can_transition(target):
            raise IllegalTransition(
                "evidence %s: illegal transition %s -> %s"
                % (self.evidence_id, self.state.value, target.value)
            )
        previous = self.state
        self.state = target
        self.history.append((previous, target, at))
        return self.state

    def refresh(self, retain_until, now):
        # type: (Optional[datetime], datetime) -> EvidenceState
        """Recompute the time-driven state (no-op while DELETED)."""
        if self.state == EvidenceState.DELETED:
            return self.state
        if retain_until is None or now <= retain_until:
            target = (
                EvidenceState.HELD
                if self.state == EvidenceState.HELD
                else EvidenceState.PRESERVED
            )
        else:
            target = EvidenceState.EXPIRED
        if target != self.state and self.can_transition(target):
            self.transition(target, at=now)
        return self.state
