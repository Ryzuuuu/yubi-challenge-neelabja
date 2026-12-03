"""Deterministic, high-throughput bond pricing engine with Indian market conventions."""

from .errors import (
    BondEngineError,
    ConvergenceError,
    MarketDataError,
    NoSolutionError,
    ValidationError,
)
from .pricing import build_context, price_from_yield, risk_metrics, yield_from_price
from .schedule import build_schedule, settlement_date
from .termsheet import TermSheet, termsheet_from_dict

__version__ = "1.0.0"

__all__ = [
    "BondEngineError",
    "ConvergenceError",
    "MarketDataError",
    "NoSolutionError",
    "TermSheet",
    "ValidationError",
    "__version__",
    "build_context",
    "build_schedule",
    "price_from_yield",
    "risk_metrics",
    "settlement_date",
    "termsheet_from_dict",
    "yield_from_price",
]
