"""Exception hierarchy.

Every failure the engine can raise on purpose derives from :class:`BondEngineError`, so
callers (CLI, API, batch jobs) can separate bad input from programming errors.
"""

from __future__ import annotations


class BondEngineError(Exception):
    """Base class for all errors raised deliberately by the engine."""


class ValidationError(BondEngineError, ValueError):
    """Input is malformed or inconsistent. Carries every problem found, not just the first."""

    def __init__(self, problems: list[str] | str) -> None:
        self.problems: list[str] = [problems] if isinstance(problems, str) else list(problems)
        super().__init__("; ".join(self.problems))


class NoSolutionError(BondEngineError, ValueError):
    """No yield (or spread) reproduces the requested price."""


class ConvergenceError(BondEngineError, ArithmeticError):
    """A root finder used up its iteration budget. Should be unreachable for valid bonds."""


class MarketDataError(BondEngineError, ValueError):
    """Market data is unusable for the requested operation."""
