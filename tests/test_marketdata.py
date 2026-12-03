"""Quote validation: every bad quote is caught with the right reason."""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta

from bondengine.marketdata import Quote, QuoteCheck, Rejection, validate_quotes

AS_OF = datetime(2025, 1, 15, 17, 0)
KNOWN = {f"B{i}" for i in range(10)}


def q(bond: str, bid: float, ask: float, minutes_ago: int = 10) -> Quote:
    return Quote(bond, AS_OF - timedelta(minutes=minutes_ago), bid, ask)


def reasons(report: object) -> dict[str, Rejection]:
    return {quote.bond_id: why for quote, why, _ in report.rejected}  # type: ignore[attr-defined]


def test_each_rejection_reason() -> None:
    quotes = [
        q("B0", 99.9, 100.1),  # fine
        q("ZZ", 99.9, 100.1),  # unknown bond
        q("B1", math.nan, 100.0),  # invalid price
        q("B2", -1.0, 100.0),  # invalid price
        q("B3", 99.9, 100.1, minutes_ago=-5),  # future
        q("B4", 99.9, 100.1, minutes_ago=60 * 30),  # stale
        q("B5", 100.2, 100.1),  # crossed
        q("B6", 95.0, 100.0),  # wide spread (5%)
        q("B7", 100.0, 100.0),  # locked market is acceptable
    ]
    report = validate_quotes(quotes, as_of=AS_OF, known_bonds=KNOWN)
    r = reasons(report)
    assert set(report.accepted) == {"B0", "B7"}
    assert r == {
        "ZZ": Rejection.UNKNOWN_BOND, "B1": Rejection.INVALID_PRICE,
        "B2": Rejection.INVALID_PRICE, "B3": Rejection.FUTURE_TIMESTAMP,
        "B4": Rejection.STALE, "B5": Rejection.CROSSED, "B6": Rejection.WIDE_SPREAD,
    }
    assert report.counts()["accepted"] == 2


def test_latest_quote_wins_regardless_of_input_order() -> None:
    old, new = q("B0", 99.0, 99.2, minutes_ago=30), q("B0", 99.5, 99.7, minutes_ago=5)
    for order in ([old, new], [new, old]):
        report = validate_quotes(order, as_of=AS_OF, known_bonds=KNOWN)
        assert report.accepted["B0"] == new
        assert reasons(report)["B0"] is Rejection.SUPERSEDED


def test_outlier_detected_within_peer_group_only() -> None:
    spreads = {f"B{i}": 0.0100 + 0.0002 * i for i in range(8)}
    spreads["B8"] = 0.0900  # 900bp in a group around 100bp: a fat-finger
    spreads["B9"] = 0.0150
    groups = {b: "AAA" for b in spreads} | {"B9": "SOV"}
    quotes = [q(b, 99.0, 99.1) for b in spreads]
    report = validate_quotes(quotes, as_of=AS_OF, known_bonds=KNOWN,
                             spread_of=lambda x: spreads[x.bond_id],
                             peer_group=lambda b: groups[b])
    assert reasons(report) == {"B8": Rejection.OUTLIER}
    assert "B9" in report.accepted  # alone in its group: not judged


def test_unpriceable_quote_is_reported() -> None:
    def boom(x: Quote) -> float:
        raise ValueError("no yield reproduces this price")

    report = validate_quotes([q("B0", 99, 99.1)], as_of=AS_OF, known_bonds=KNOWN,
                             spread_of=boom)
    assert reasons(report) == {"B0": Rejection.UNPRICEABLE}
    assert not report.accepted


def test_validation_is_order_independent() -> None:
    rng = random.Random(7)
    quotes = [q(f"B{rng.randrange(10)}", 99 + rng.random(), 99.5 + rng.random(),
                minutes_ago=rng.randrange(-10, 2000)) for _ in range(200)]
    base = validate_quotes(quotes, as_of=AS_OF, known_bonds=KNOWN, check=QuoteCheck())
    shuffled = quotes[:]
    rng.shuffle(shuffled)
    other = validate_quotes(shuffled, as_of=AS_OF, known_bonds=KNOWN)
    assert base.accepted == other.accepted
    assert sorted(map(repr, base.rejected)) == sorted(map(repr, other.rejected))
