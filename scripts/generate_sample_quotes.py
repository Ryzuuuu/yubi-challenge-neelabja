"""Regenerate data/sample/quotes.csv (illustrative market quotes).

Clean quotes are produced by pricing each bond at an assumed spread over the sample
G-Sec curve, then a handful of deliberately bad rows are appended so the validation
stage has something to reject: a crossed market, a stale quote, a future timestamp, an
unknown bond, a NaN price, a too-wide market, a superseded quote and a fat-finger price.

Run from the repository root:  python scripts/generate_sample_quotes.py
"""

from __future__ import annotations

import csv
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bondengine.calendars import HolidayCalendar, register_calendar  # noqa: E402
from bondengine.curve import bootstrap, price_on_curve  # noqa: E402
from bondengine.io import load_par_curve, load_termsheets  # noqa: E402
from bondengine.pricing import build_context, price_from_yield  # noqa: E402
from bondengine.schedule import build_schedule, settlement_date  # noqa: E402

TRADE_DATE = date(2026, 12, 3)
STAMP = "2026-12-03T16:{:02d}:00"
SPREADS_BP = {  # assumed Z-spread over the G-Sec curve
    "SOV": 2, "AAA": 82, "AA+": 115, "AA": 140, "AA-": 265, "A+": 310, "SOV-US": 0,
}
HALF_SPREAD = {"SOV": 0.02, "SOV-US": 0.01}  # half bid/ask in price points; default 0.08


def main() -> None:
    register_calendar(HolidayCalendar.from_json(ROOT / "data" / "calendars" / "IN.json"))
    bonds = load_termsheets(ROOT / "data" / "sample" / "termsheets.json")
    curve = bootstrap(TRADE_DATE, load_par_curve(ROOT / "data" / "sample" / "gsec_par_curve.csv"))
    rows: list[list[str]] = []
    for i, ts in enumerate(bonds):
        if ts.maturity_date <= TRADE_DATE:
            continue
        ctx = build_context(build_schedule(ts), settlement_date(ts, TRADE_DATE))
        if ts.currency != "INR":  # no USD curve in the sample: quote at a 4.30% yield
            clean = price_from_yield(ctx, 0.043).clean
        else:
            z = SPREADS_BP[ts.rating] / 1e4 + (i % 5 - 2) * 0.0002  # a little dispersion
            clean = price_on_curve(ctx, curve, z) - ctx.accrued.per_100
        half = HALF_SPREAD.get(ts.rating, 0.08)
        rows.append([ts.id, STAMP.format(i % 60), f"{clean - half:.4f}", f"{clean + half:.4f}"])

    by_id = {r[0]: r for r in rows}
    # A superseded quote: an older, different price for the same bond.
    old = by_id["NCD-AAA-780-2028"]
    rows.append([old[0], "2026-12-03T10:15:00", f"{float(old[2]) - 0.3:.4f}",
                 f"{float(old[3]) - 0.3:.4f}"])
    # Bad rows.
    rows = [r for r in rows if r[0] not in {
        "GS-654-2032", "NCD-AAA-772-2027", "GS-692-2039", "NCD-STEP-840-2029", "TB-364-2027",
    }]
    rows += [
        ["GS-654-2032", "2026-12-03T16:40:00", "99.9000", "99.7000"],  # crossed
        ["NCD-AAA-772-2027", "2026-12-01T15:00:00", "100.1000", "100.2500"],  # stale
        ["GS-692-2039", "2026-12-04T09:00:00", "101.2000", "101.2500"],  # future
        ["UNKNOWN-BOND-1", "2026-12-03T16:00:00", "99.0000", "99.1000"],  # unknown
        ["NCD-STEP-840-2029", "2026-12-03T16:05:00", "nan", "101.0000"],  # NaN
        ["TB-364-2027", "2026-12-03T16:10:00", "94.0000", "97.0000"],  # too wide
    ]
    fat = by_id["NCD-AAA-810-2031"]  # fat finger: about 6 points too low
    rows = [r for r in rows if r[0] != fat[0]]
    rows.append([fat[0], fat[1], f"{float(fat[2]) - 6:.4f}", f"{float(fat[3]) - 6:.4f}"])
    rows.sort(key=lambda r: (r[1], r[0]))
    out = ROOT / "data" / "sample" / "quotes.csv"
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["bond_id", "timestamp", "bid", "ask"])
        writer.writerows(rows)
    print(f"wrote {len(rows)} quotes to {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
