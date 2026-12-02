"""SMT-style argument auditor: finite-domain model finding over natural-language claims."""

from .core import Solver, SpecError
from .engine import audit, normalize_sorts
from . import lean
from . import report

__all__ = ["audit", "normalize_sorts", "Solver", "SpecError", "lean", "report"]
__version__ = "0.1.0"
