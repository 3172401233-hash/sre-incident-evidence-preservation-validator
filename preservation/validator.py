"""Preservation validator: computes retainable ranges, access subjects,
mistaken deletions, access violations and recovery order.

Timeline rules (deterministic race resolution):
  * retention extensions and new references are applied before cleanup
    events sharing the same timestamp (retention always wins a tie);
  * a ``time_only`` cleaner judges expiry by its own incident only and
    may delete evidence still retained for another incident -- that is
    recorded as a mistaken deletion and queued for recovery;
  * a ``reference_aware`` cleaner re-checks the global retention window
    and backs off instead of deleting.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Dict, List, Optional

from .models import (
    AccessPermission,
    AccessViolation,
    CleanupEvent,
    Evidence,
    EvidenceState,
    Incident,
    MistakenDeletion,
    RaceConflict,
    Reference,
    RetentionExtension,
    RetentionPolicy,
)
from .state_machine import EvidenceStateMachine

_INDEFINITE = None  # retain_until is None while any referencing incident is open


@dataclass
class EvidenceReport:
    evidence_id: str
    path: str
    retain_from: object
    retain_until: Optional[object]  # None => indefinite (open incident)
    state: EvidenceState
    subjects: List[str] = field(default_factory=list)


@dataclass
class PreservationReport:
    evaluated_at: object
    objects: Dict[str, EvidenceReport] = field(default_factory=dict)
    mistaken_deletions: List[MistakenDeletion] = field(default_factory=list)
    access_violations: List[AccessViolation] = field(default_factory=list)
    race_conflicts: List[RaceConflict] = field(default_factory=list)
    recovery_order: List[str] = field(default_factory=list)


class PreservationValidator:
    def __init__(
        self,
        evidence,
        incidents,
        policies,
        references,
        permissions,
        cleanup_events,
        extensions=None,
    ):
        self.evidence = {e.evidence_id: e for e in evidence}
        self.incidents = {i.incident_id: i for i in incidents}
        self.policies = {p.policy_id: p for p in policies}
        self.references = list(references)
        self.permissions = list(permissions)
        self.cleanup_events = list(cleanup_events)
        self.extensions = list(extensions or [])
        self.machines = {
            eid: EvidenceStateMachine(eid) for eid in self.evidence
        }

    # ------------------------------------------------------------------
    # retention computation
    # ------------------------------------------------------------------
    def _policy_for_incident(self, incident_id):
        for policy in self.policies.values():
            if policy.incident_id == incident_id:
                return policy
        return None

    def _incident_retain_until(self, incident_id, at):
        """Retention horizon contributed by one incident.

        Returns None (indefinite) while the incident is still open or
        when no policy exists (conservative: keep everything).
        """
        incident = self.incidents[incident_id]
        if incident.is_open:
            return _INDEFINITE
        policy = self._policy_for_incident(incident_id)
        if policy is None:
            return _INDEFINITE
        extra = sum(
            ext.extra_days
            for ext in self.extensions
            if ext.policy_id == policy.policy_id and ext.granted_at <= at
        )
        return incident.closed_at + timedelta(days=policy.retain_days + extra)

    def _referencing_incidents(self, evidence_id, at):
        return [
            ref.incident_id
            for ref in self.references
            if ref.evidence_id == evidence_id and ref.referenced_at <= at
        ]

    def retain_until(self, evidence_id, at):
        """Global retention horizon across all referencing incidents."""
        horizons = []
        for incident_id in self._referencing_incidents(evidence_id, at):
            horizon = self._incident_retain_until(incident_id, at)
            if horizon is _INDEFINITE:
                return _INDEFINITE
            horizons.append(horizon)
        if not horizons:
            return self.evidence[evidence_id].created_at
        return max(horizons)

    # ------------------------------------------------------------------
    # event timeline
    # ------------------------------------------------------------------
    def _timeline(self):
        # kind priority: extensions (0) and references (1) beat cleanups (2)
        events = []
        for ext in self.extensions:
            events.append((ext.granted_at, 0, "extension", ext))
        for ref in self.references:
            events.append((ref.referenced_at, 1, "reference", ref))
        for event in self.cleanup_events:
            events.append((event.timestamp, 2, "cleanup", event))
        events.sort(key=lambda item: (item[0], item[1], _event_id(item[3])))
        return events

    def _apply_cleanup(self, event, report):
        machine = self.machines[event.evidence_id]
        if machine.state == EvidenceState.DELETED:
            report.race_conflicts.append(
                RaceConflict(
                    kind="duplicate_delete",
                    evidence_id=event.evidence_id,
                    event_id=event.event_id,
                    detail="evidence already deleted; concurrent cleanup lost the race",
                )
            )
            return

        horizon = self.retain_until(event.evidence_id, event.timestamp)
        still_retained = horizon is _INDEFINITE or event.timestamp <= horizon

        if still_retained and event.mode == "reference_aware":
            # safe cleaner backs off instead of racing the retention window
            return

        if still_retained:
            blocking = self._blocking_incidents(event)
            machine.transition(EvidenceState.DELETED, at=event.timestamp)
            report.mistaken_deletions.append(
                MistakenDeletion(
                    evidence_id=event.evidence_id,
                    path=self.evidence[event.evidence_id].path,
                    deleted_at=event.timestamp,
                    deleted_by=event.actor,
                    retain_until=horizon,
                    blocking_incidents=blocking,
                )
            )
        else:
            machine.transition(EvidenceState.DELETED, at=event.timestamp)

    def _blocking_incidents(self, event):
        blocking = []
        for incident_id in self._referencing_incidents(
            event.evidence_id, event.timestamp
        ):
            horizon = self._incident_retain_until(incident_id, event.timestamp)
            if horizon is _INDEFINITE or event.timestamp <= horizon:
                blocking.append(incident_id)
        return sorted(blocking)

    # ------------------------------------------------------------------
    # access analysis
    # ------------------------------------------------------------------
    def _access_analysis(self, report, now):
        for ev_id, ev in self.evidence.items():
            machine = self.machines[ev_id]
            horizon = self.retain_until(ev_id, now)
            window_end = horizon  # None => still open-ended
            subjects = []
            required_clearance = max(
                [ev.classification]
                + [
                    self.incidents[ref.incident_id].classification
                    for ref in self.references
                    if ref.evidence_id == ev_id
                ]
            )
            for perm in self.permissions:
                if perm.evidence_id != ev_id:
                    continue
                in_window = perm.valid_from >= ev.created_at and (
                    window_end is None or perm.valid_from <= window_end
                )
                if in_window and perm.subject not in subjects:
                    subjects.append(perm.subject)
                if window_end is not None and perm.valid_to > window_end:
                    report.access_violations.append(
                        AccessViolation(
                            kind="retention_overflow",
                            subject=perm.subject,
                            evidence_id=ev_id,
                            detail="permission valid_to %s exceeds retain_until %s"
                            % (perm.valid_to, window_end),
                        )
                    )
                if perm.clearance < required_clearance:
                    report.access_violations.append(
                        AccessViolation(
                            kind="uncleared_subject",
                            subject=perm.subject,
                            evidence_id=ev_id,
                            detail="clearance %d < required %d"
                            % (perm.clearance, required_clearance),
                        )
                    )
                if machine.state == EvidenceState.DELETED:
                    deleted_at = machine.history[-1][2]
                    if deleted_at is not None and perm.valid_to > deleted_at:
                        report.access_violations.append(
                            AccessViolation(
                                kind="deleted_access",
                                subject=perm.subject,
                                evidence_id=ev_id,
                                detail="permission extends past deletion at %s"
                                % deleted_at,
                            )
                        )
            report.objects[ev_id] = EvidenceReport(
                evidence_id=ev_id,
                path=ev.path,
                retain_from=ev.created_at,
                retain_until=horizon,
                state=machine.state,
                subjects=sorted(subjects),
            )

    # ------------------------------------------------------------------
    # recovery
    # ------------------------------------------------------------------
    @staticmethod
    def _recovery_key(item):
        # most blocking incidents first; indefinite retention most urgent;
        # then earliest horizon; deterministic id tie-break
        horizon = item.retain_until
        horizon_key = (0,) if horizon is None else (1, horizon.toordinal() * 86400 + horizon.hour * 3600 + horizon.minute * 60 + horizon.second)
        return (-len(item.blocking_incidents), horizon_key, item.evidence_id)

    # ------------------------------------------------------------------
    # main entry
    # ------------------------------------------------------------------
    def validate(self, now=None):
        if now is None:
            stamps = [e.created_at for e in self.evidence.values()]
            stamps += [i.opened_at for i in self.incidents.values()]
            stamps += [i.closed_at for i in self.incidents.values() if i.closed_at]
            stamps += [r.referenced_at for r in self.references]
            stamps += [c.timestamp for c in self.cleanup_events]
            stamps += [x.granted_at for x in self.extensions]
            now = max(stamps)

        report = PreservationReport(evaluated_at=now)
        for _, _, kind, payload in self._timeline():
            if kind == "cleanup":
                self._apply_cleanup(payload, report)
            # extensions/references are already reflected in retain_until()

        for ev_id, machine in self.machines.items():
            machine.refresh(self.retain_until(ev_id, now), now)

        self._access_analysis(report, now)
        report.recovery_order = [
            item.evidence_id
            for item in sorted(report.mistaken_deletions, key=self._recovery_key)
        ]
        return report


def _event_id(payload):
    return getattr(
        payload, "event_id", None
    ) or getattr(payload, "extension_id", None) or getattr(
        payload, "referenced_at", None
    ) or ""
