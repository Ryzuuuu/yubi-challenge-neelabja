"""Market-data hygiene: decide which quotes are fit to price from, and say why not.

Quotes are clean prices per 100. Every rejected quote carries a reason code so a
downstream desk or audit can see exactly what was dropped. Checks, in order:

1. unknown bond, 2. non-finite or non-positive prices, 3. timestamp in the future,
4. stale (older than ``max_age``), 5. crossed market (bid > ask), 6. spread wider than
``max_relative_spread``, 7. superseded by a newer quote for the same bond, and finally
8. cross-sectional outliers: a bond whose spread to the curve sits more than ``mad_k``
robust standard deviations from the median of its peers.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from .errors import MarketDataError


class Rejection(StrEnum):
    UNKNOWN_BOND = "UNKNOWN_BOND"
    INVALID_PRICE = "INVALID_PRICE"
    FUTURE_TIMESTAMP = "FUTURE_TIMESTAMP"
    STALE = "STALE"
    CROSSED = "CROSSED"
    WIDE_SPREAD = "WIDE_SPREAD"
    SUPERSEDED = "SUPERSEDED"
    OUTLIER = "OUTLIER"
    UNPRICEABLE = "UNPRICEABLE"


@dataclass(frozen=True)
class Quote:
    bond_id: str
    timestamp: datetime
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)


@dataclass(frozen=True)
class QuoteCheck:
    max_age: timedelta = timedelta(hours=24)
    max_relative_spread: float = 0.02  # (ask - bid) / mid
    mad_k: float = 5.0
    min_peers_for_outliers: int = 5


@dataclass
class DataQualityReport:
    accepted: dict[str, Quote] = field(default_factory=dict)
    rejected: list[tuple[Quote, Rejection, str]] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {"accepted": len(self.accepted)}
        for _, reason, _ in self.rejected:
            out[reason.value] = out.get(reason.value, 0) + 1
        return out


def _robust_scale(values: list[float]) -> tuple[float, float]:
    """Median and MAD scaled to a normal standard deviation (x 1.4826)."""
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values) * 1.4826
    return med, mad


def validate_quotes(
    quotes: Iterable[Quote],
    *,
    as_of: datetime,
    known_bonds: set[str],
    check: QuoteCheck = QuoteCheck(),
    spread_of: Callable[[Quote], float] | None = None,
    peer_group: Callable[[str], str] | None = None,
) -> DataQualityReport:
    """Filter quotes; ``spread_of`` maps a quote to its spread over the curve (decimal).

    Outliers are judged within peer groups (``peer_group(bond_id)``, e.g. sovereign vs
    AAA corporate) because a 150bp spread is normal for one and absurd for the other.
    Without ``spread_of`` the outlier stage is skipped. Ordering of the input does not
    matter: ties on timestamp for the same bond are broken by (bid, ask) so the result is
    deterministic.
    """
    report = DataQualityReport()
    latest: dict[str, Quote] = {}
    candidates: dict[str, list[Quote]] = {}

    def reject(q: Quote, why: Rejection, detail: str) -> None:
        report.rejected.append((q, why, detail))

    for q in quotes:
        if q.bond_id not in known_bonds:
            reject(q, Rejection.UNKNOWN_BOND, f"no term sheet for {q.bond_id!r}")
            continue
        if not (math.isfinite(q.bid) and math.isfinite(q.ask)) or q.bid <= 0 or q.ask <= 0:
            reject(q, Rejection.INVALID_PRICE, f"bid={q.bid} ask={q.ask}")
            continue
        if q.timestamp > as_of:
            reject(q, Rejection.FUTURE_TIMESTAMP,
                   f"{q.timestamp.isoformat()} > {as_of.isoformat()}")
            continue
        if as_of - q.timestamp > check.max_age:
            reject(q, Rejection.STALE, f"age {as_of - q.timestamp} > {check.max_age}")
            continue
        if q.bid > q.ask:
            reject(q, Rejection.CROSSED, f"bid {q.bid} > ask {q.ask}")
            continue
        if (q.ask - q.bid) / q.mid > check.max_relative_spread:
            reject(q, Rejection.WIDE_SPREAD,
                   f"spread {(q.ask - q.bid) / q.mid:.4%} > {check.max_relative_spread:.2%}")
            continue
        candidates.setdefault(q.bond_id, []).append(q)

    # Second pass, so the winner (and every "superseded by" message) does not depend on
    # the order quotes arrived in. Ties on timestamp are broken by (bid, ask).
    for bond_id, group in candidates.items():
        group.sort(key=lambda x: (x.timestamp, x.bid, x.ask))
        winner = group[-1]
        latest[bond_id] = winner
        for older in group[:-1]:
            reject(older, Rejection.SUPERSEDED, f"newer quote at {winner.timestamp.isoformat()}")

    if spread_of is not None:
        spreads: dict[str, float] = {}
        for bond_id, q in sorted(latest.items()):
            try:
                spreads[bond_id] = spread_of(q)
            except (ArithmeticError, ValueError) as exc:
                reject(q, Rejection.UNPRICEABLE, str(exc))
        for bond_id in [b for b in latest if b not in spreads]:
            del latest[bond_id]
        groups: dict[str, dict[str, float]] = {}
        for bond_id, sp in spreads.items():
            key = peer_group(bond_id) if peer_group else "ALL"
            groups.setdefault(key, {})[bond_id] = sp
        for key, members in sorted(groups.items()):
            if len(members) < check.min_peers_for_outliers:
                continue
            med, scale = _robust_scale(list(members.values()))
            scale = max(scale, 1e-4)  # 1bp floor: identical spreads must not make 0 a cliff
            for bond_id, sp in sorted(members.items()):
                z = abs(sp - med) / scale
                if z > check.mad_k:
                    reject(latest.pop(bond_id), Rejection.OUTLIER,
                           f"spread {sp * 1e4:.1f}bp is {z:.1f} robust sd from the {key} "
                           f"median {med * 1e4:.1f}bp")

    report.accepted = dict(sorted(latest.items()))
    return report


def quotes_by_bond(report: DataQualityReport) -> Mapping[str, Quote]:
    if not report.accepted:
        raise MarketDataError("no usable quotes after validation")
    return report.accepted
