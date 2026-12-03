"""Harmonia — master data migration readiness for an ERP carve-out.

Profile a legacy extract, harmonise its value sets onto the target's, test it
against data quality rules owned by the business, find the orphans and the
duplicates, hold back what would break, and reconcile what was loaded.
"""

from .model import Defect, Dimension, FieldProfile, GateResult, Severity
from .pipeline import DomainConfig, RunResult, build_workbook, read_csv, run_domain, write_csv
from .reconcile import ReconciliationResult, reconcile

__version__ = "0.1.0"

__all__ = [
    "Defect",
    "Dimension",
    "DomainConfig",
    "FieldProfile",
    "GateResult",
    "ReconciliationResult",
    "RunResult",
    "Severity",
    "build_workbook",
    "read_csv",
    "reconcile",
    "run_domain",
    "write_csv",
]
