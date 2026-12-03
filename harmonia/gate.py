"""The pre-load gate.

Everything upstream produces findings. This is where they turn into a
decision: which records go into the load file, and which are held back.

The gate is the step that makes a migration dry run meaningful. Loading
everything and reading the error log afterwards means the target system now
holds partial, half-corrected data that somebody has to clean in place. Holding
the bad records back means the load is clean and the defect register is the
only thing that needs working through.
"""

from __future__ import annotations

from collections.abc import Iterable

from .model import Defect, GateResult, Severity
from .profile import normalise


def apply_gate(
    records: Iterable[dict[str, str]],
    defects: Iterable[Defect],
    *,
    domain: str,
    key_field: str,
    extra_held_keys: Iterable[str] = (),
) -> GateResult:
    """Split records into load-ready and held, given the defects found.

    `extra_held_keys` carries holds that are not expressed as a per-record
    defect — an unmapped value, for instance, is one finding about a value
    that may touch thousands of records.
    """
    records = list(records)
    defects = list(defects)

    blocked: set[str] = {
        d.record_key for d in defects if d.severity is Severity.BLOCKING
    }
    blocked.update(normalise(k) for k in extra_held_keys if normalise(k))

    load_ready: list[str] = []
    held: list[str] = []
    for record in records:
        key = normalise(record.get(key_field)) or "<missing key>"
        if key in blocked:
            held.append(key)
        else:
            load_ready.append(key)

    return GateResult(
        domain=domain,
        total_records=len(records),
        load_ready_keys=load_ready,
        held_keys=held,
        defects=defects,
    )


def load_file_rows(
    records: Iterable[dict[str, str]],
    result: GateResult,
    *,
    key_field: str,
) -> list[dict[str, str]]:
    """The records that cleared the gate, in source order."""
    ready = set(result.load_ready_keys)
    return [r for r in records if normalise(r.get(key_field)) in ready]


def held_rows(
    records: Iterable[dict[str, str]],
    result: GateResult,
    *,
    key_field: str,
) -> list[dict[str, str]]:
    """The records the gate held back, in source order."""
    held = set(result.held_keys)
    return [r for r in records if normalise(r.get(key_field)) in held]
