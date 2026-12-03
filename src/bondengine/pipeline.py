"""End-to-end run: the thing ``make run`` executes.

Stages (each one's output feeds the next):

1. load calendars, term sheets, quotes, the benchmark par curve and the issuance book
2. build every cash-flow schedule
3. bootstrap the zero curve and check it reprices its inputs to par
4. validate quotes (reason codes, peer-group outlier screen on Z-spreads)
5. value every bond: market mid where a clean quote survived, otherwise matrix pricing
   at the median Z-spread of its rating peers; yields, risk, Z-spreads, settlement cash
6. issuance: fit price elasticity of demand to the book, find the cut-off for the
   target size, and the revenue-maximising price inside the issuer's bounds
7. self-check every invariant on every valued bond
8. stress: thousands of random bonds through the vectorised engine, invariants checked
9. benchmarks, then write outputs and a SHA-256 digest of the deterministic part
"""

from __future__ import annotations

import math
import statistics
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np

from . import bench
from .batch import compile_book, price_batch, yield_batch
from .calendars import HolidayCalendar, register_calendar
from .curve import ParInstrument, ZeroCurve, bootstrap, price_on_curve, z_spread
from .demand import cumulative_demand, discrete_cutoff, fit_constant_elasticity, fit_linear_demand
from .errors import BondEngineError, ValidationError
from .io import (
    digest,
    load_book,
    load_par_curve,
    load_quotes,
    load_termsheets,
    read_json,
    write_csv,
    write_json,
)
from .marketdata import DataQualityReport, Quote, QuoteCheck, validate_quotes
from .pricing import (
    BondContext,
    build_context,
    dirty_price,
    price_from_yield,
    risk_metrics,
    yield_floor,
    yield_from_price,
)
from .schedule import Schedule, build_schedule, settlement_date
from .synthetic import random_contexts
from .termsheet import TermSheet, termsheet_from_dict


@dataclass(frozen=True)
class RunConfig:
    base: Path
    trade_date: date
    as_of: datetime
    calendar_file: Path | None
    termsheets: Path
    quotes: Path
    par_curve: Path
    issuance: Path | None
    book: Path | None
    quote_check: QuoteCheck
    stress_seed: int
    stress_bonds: int
    scalar_calls: int
    curve_currency: str

    @classmethod
    def load(cls, path: str | Path) -> RunConfig:
        path = Path(path)
        raw = read_json(path)
        base = path.parent

        def p(key: str) -> Path | None:
            return (base / str(raw[key])).resolve() if raw.get(key) else None

        qc = raw.get("quote_check", {})
        try:
            return cls(
                base=base,
                trade_date=date.fromisoformat(raw["trade_date"]),
                as_of=datetime.fromisoformat(raw["as_of"]),
                calendar_file=p("calendar_file"),
                termsheets=p("termsheets") or base / "termsheets.json",
                quotes=p("quotes") or base / "quotes.csv",
                par_curve=p("par_curve") or base / "par_curve.csv",
                issuance=p("issuance"),
                book=p("book"),
                quote_check=QuoteCheck(
                    max_age=timedelta(hours=float(qc.get("max_age_hours", 24))),
                    max_relative_spread=float(qc.get("max_relative_spread", 0.02)),
                    mad_k=float(qc.get("mad_k", 5.0)),
                    min_peers_for_outliers=int(qc.get("min_peers", 5)),
                ),
                stress_seed=int(raw.get("stress", {}).get("seed", 1)),
                stress_bonds=int(raw.get("stress", {}).get("bonds", 2000)),
                scalar_calls=int(raw.get("benchmark", {}).get("scalar_calls", 2000)),
                curve_currency=str(raw.get("curve_currency", "INR")),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise ValidationError(f"{path}: bad run configuration: {exc}") from exc


class InvariantLedger:
    """Counts every invariant check made during a run and keeps any violations."""

    def __init__(self) -> None:
        self.checks: dict[str, int] = {}
        self.violations: list[str] = []
        self.max_error: dict[str, float] = {}

    def check(self, name: str, ok: bool, detail: str = "", error: float | None = None) -> None:
        self.checks[name] = self.checks.get(name, 0) + 1
        if error is not None:
            self.max_error[name] = max(self.max_error.get(name, 0.0), abs(error))
        if not ok:
            self.violations.append(f"{name}: {detail}")

    @property
    def total(self) -> int:
        return sum(self.checks.values())


def _value_bond(ts: TermSheet, ctx: BondContext, clean: float, ledger: InvariantLedger,
                curve: ZeroCurve | None) -> dict[str, Any]:
    y = yield_from_price(ctx, clean)
    res = price_from_yield(ctx, y)
    risk = risk_metrics(ctx, y)
    rt = price_from_yield(ctx, y).clean - clean
    ledger.check("price_yield_round_trip", abs(rt) <= 1e-9, f"{ts.id}: {rt}", rt)
    ledger.check("dirty_eq_clean_plus_accrued",
                 abs(res.clean + res.accrued - res.dirty) <= 1e-12, ts.id,
                 res.clean + res.accrued - res.dirty)
    ledger.check("convexity_positive", risk.convexity > 0, ts.id)
    ledger.check("price_decreasing_in_yield",
                 dirty_price(ctx, y) > dirty_price(ctx, y + 1e-4), ts.id)
    zs = z_spread(ctx, curve, res.dirty) if curve is not None else None
    return {
        "yield": y, "clean": res.clean, "dirty": res.dirty, "accrued": res.accrued,
        "accrued_amount": ctx.accrued.amount, "ex_interest": ctx.accrued.ex_interest,
        "macaulay_duration": risk.macaulay_duration,
        "modified_duration": risk.modified_duration, "convexity": risk.convexity,
        "dv01": risk.dv01, "yield_elasticity": risk.yield_elasticity,
        "z_spread_bp": None if zs is None else zs * 1e4,
        "settlement_amount_per_bond": res.settlement_amount(ctx, 1),
    }


def _issuance(cfg: RunConfig, ledger: InvariantLedger) -> dict[str, Any] | None:
    if cfg.issuance is None or cfg.book is None:
        return None
    spec = read_json(cfg.issuance)
    ts = termsheet_from_dict(spec["bond"])
    settle = date.fromisoformat(str(spec["settlement_date"]))
    target = float(spec["target_amount"])
    lo, hi = (float(x) for x in spec["price_bounds"])
    ctx = build_context(build_schedule(ts), settle)
    bids_yield = load_book(cfg.book)
    bids = [(price_from_yield(ctx, y).clean, amount) for y, amount in bids_yield]
    prices, cumulative = cumulative_demand(bids)
    const = fit_constant_elasticity(prices, cumulative)
    linear = fit_linear_demand(prices, cumulative)
    total = cumulative[-1]
    model_price = const.price_for_quantity(target)
    model_yield = yield_from_price(ctx, model_price)
    book_price = discrete_cutoff(bids, target)
    book_yield = None if book_price is None else yield_from_price(ctx, book_price)
    rev_price = linear.revenue_maximising_price(lo, hi)
    duration = risk_metrics(ctx, model_yield).modified_duration
    ledger.check("demand_slopes_down", const.elasticity < 0 and linear.slope < 0,
                 f"elasticity {const.elasticity}")
    ledger.check("demand_ci_contains_estimate",
                 const.ci_low <= const.elasticity <= const.ci_high, "CI")
    return {
        "bond": ts.id, "settlement_date": settle, "target_amount": target,
        "amount_unit": spec.get("amount_unit", "units"), "book_total": total,
        "bids": len(bids), "coverage_ratio": total / target,
        "constant_elasticity": {
            "elasticity": const.elasticity, "ci95": [const.ci_low, const.ci_high],
            "std_error": const.std_error, "r_squared": const.r_squared,
        },
        "linear": {"slope_per_price_point": linear.slope, "r_squared": linear.r_squared,
                   "elasticity_at_cutoff": linear.elasticity_at(model_price)},
        "model_cutoff": {"clean_price": model_price, "yield": model_yield},
        "book_cutoff": {"clean_price": book_price, "yield": book_yield},
        "revenue_maximising": {"clean_price": rev_price,
                               "yield": yield_from_price(ctx, rev_price),
                               "bounds": [lo, hi]},
        "demand_change_per_bp_pct": const.yield_semi_elasticity(duration) * 1e-4 * 100,
        "modified_duration_at_cutoff": duration,
    }


def _stress(cfg: RunConfig, ledger: InvariantLedger, n: int) -> tuple[dict[str, Any],
                                                                      list[BondContext],
                                                                      np.ndarray]:
    pairs = list(random_contexts(cfg.stress_seed, n))
    contexts = [c for c, _ in pairs]
    yields = np.array([max(y, yield_floor(c) + 0.02) for c, y in pairs])
    book = compile_book(contexts)
    clean = price_batch(book, yields)
    up = price_batch(book, yields + 1e-3)
    usable = clean > 1e-6
    solved = yield_batch(book, clean)
    rt = np.abs(solved.yields - yields)[usable]
    mono = bool(np.all(up[usable] < clean[usable]))
    ledger.check("stress_round_trip", bool(np.all(rt <= 1e-9)),
                 f"max {float(rt.max()):.3e}", float(rt.max()))
    ledger.check("stress_monotone", mono, "price not decreasing in yield")
    ledger.check("stress_all_solved", bool(solved.solved[usable].all()), "unsolved yields")
    sample = np.flatnonzero(usable)[:300]
    parity = max(abs(price_from_yield(contexts[i], float(yields[i])).clean - float(clean[i]))
                 for i in sample)
    ledger.check("stress_batch_scalar_parity", parity <= 1e-9, f"{parity:.3e}", parity)
    return ({"bonds": n, "seed": cfg.stress_seed, "usable": int(usable.sum()),
             "max_round_trip_error": float(rt.max()), "batch_scalar_max_diff": parity,
             "price_digest": digest([float(x) for x in np.round(clean, 8)])},
            contexts, yields)


def _build_schedules(bonds: list[TermSheet], ledger: InvariantLedger) -> dict[str, Schedule]:
    schedules: dict[str, Schedule] = {ts.id: build_schedule(ts) for ts in bonds}
    for ts in bonds:
        flows = schedules[ts.id].flows
        ledger.check("principal_conserved",
                     schedules[ts.id].total_principal
                     == ts.face_value * (1 + ts.redemption_premium), ts.id)
        ledger.check("payment_dates_increasing",
                     all(b.payment_date > a.payment_date for a, b in pairwise(flows)), ts.id)
    return schedules


def _build_curve(trade_date: date, par: list[ParInstrument], ledger: InvariantLedger) -> ZeroCurve:
    curve = bootstrap(trade_date, par)
    for inst in par:
        n = round(inst.tenor * inst.frequency)
        if n >= 1:
            coupon = 100 * inst.par_yield / inst.frequency
            pv = math.fsum([coupon * curve.discount(k / inst.frequency) for k in range(1, n + 1)]
                           + [100 * curve.discount(inst.tenor)])
        else:
            pv = 100 * (1 + inst.par_yield * inst.tenor) * curve.discount(inst.tenor)
        ledger.check("curve_reprices_par", abs(pv - 100) <= 1e-8, f"{inst.tenor}y", pv - 100)
    return curve


@dataclass(frozen=True)
class _Market:
    """Everything valuation needs about the trade date: contexts, curve, accepted quotes."""

    cfg: RunConfig
    by_id: dict[str, TermSheet]
    contexts: dict[str, BondContext]
    status: dict[str, str]
    curve: ZeroCurve

    @classmethod
    def build(cls, cfg: RunConfig, bonds: list[TermSheet], schedules: dict[str, Schedule],
              curve: ZeroCurve) -> _Market:
        contexts: dict[str, BondContext] = {}
        status: dict[str, str] = {}
        for ts in bonds:
            settle = settlement_date(ts, cfg.trade_date)
            if settle >= ts.maturity_date:
                status[ts.id] = "MATURED"
                continue
            try:
                contexts[ts.id] = build_context(schedules[ts.id], settle)
            except ValidationError as exc:
                status[ts.id] = f"NOT_PRICEABLE: {exc}"
        return cls(cfg, {ts.id: ts for ts in bonds}, contexts, status, curve)

    def on_curve(self, ts: TermSheet) -> bool:
        return ts.currency == self.cfg.curve_currency

    def peer_key(self, bond_id: str) -> str:
        ts = self.by_id[bond_id]
        return f"{ts.currency}:{ts.rating}"

    def spread_of(self, quote: Quote) -> float:
        ctx = self.contexts.get(quote.bond_id)
        if ctx is None:
            raise ValueError("bond is matured or not priceable on this date")
        if not self.on_curve(self.by_id[quote.bond_id]):
            return 0.0
        return z_spread(ctx, self.curve, quote.mid + ctx.accrued.per_100)


@dataclass(frozen=True)
class _Marks:
    """Where each bond's clean price comes from: its own mid, or its peers' spread."""

    accepted: dict[str, Quote]
    peer_spreads: dict[str, list[float]]
    corporate: list[float]

    @classmethod
    def build(cls, market: _Market, report: DataQualityReport) -> _Marks:
        peer_spreads: dict[str, list[float]] = {}
        for bond_id, quote in report.accepted.items():
            if market.on_curve(market.by_id[bond_id]):
                peer_spreads.setdefault(market.peer_key(bond_id), []).append(
                    market.spread_of(quote))
        corporate = [s for k, v in peer_spreads.items() if not k.endswith(":SOV") for s in v]
        return cls(dict(report.accepted), peer_spreads, corporate)

    def clean_price(self, market: _Market, ts: TermSheet) -> tuple[float, str] | None:
        """(clean price, source), or None when there is neither a quote nor a curve."""
        quote = self.accepted.get(ts.id)
        if quote is not None:
            return quote.mid, "MARKET_MID"
        if not market.on_curve(ts):
            return None
        peers = self.peer_spreads.get(market.peer_key(ts.id))
        if peers:
            zs, source = statistics.median(peers), f"MATRIX:{ts.rating}"
        elif self.corporate and ts.rating != "SOV":
            zs, source = statistics.median(self.corporate), "MATRIX:ALL_CORPORATE"
        else:
            zs, source = 0.0, "MODEL:CURVE"
        ctx = market.contexts[ts.id]
        return price_on_curve(ctx, market.curve, zs) - ctx.accrued.per_100, source


def _valuations(bonds: list[TermSheet], market: _Market, marks: _Marks,
                ledger: InvariantLedger) -> list[dict[str, Any]]:
    valuations: list[dict[str, Any]] = []
    for ts in bonds:
        row: dict[str, Any] = {"id": ts.id, "market": ts.market, "rating": ts.rating,
                               "currency": ts.currency, "maturity": ts.maturity_date}
        valuations.append(row)
        if ts.id in market.status:
            row["status"] = market.status[ts.id]
            continue
        ctx = market.contexts[ts.id]
        row["settlement_date"] = ctx.settle
        try:
            mark = marks.clean_price(market, ts)
            if mark is None:
                row["status"] = "NO_PRICE: no quote and no curve in this currency"
                continue
            clean, source = mark
            row.update(_value_bond(ts, ctx, clean, ledger,
                                   market.curve if market.on_curve(ts) else None))
            row["status"], row["source"] = "PRICED", source
        except BondEngineError as exc:
            row["status"] = f"ERROR: {exc}"
    return valuations


VALUATION_COLUMNS = ["id", "status", "source", "settlement_date", "clean", "dirty", "accrued",
                     "yield", "z_spread_bp", "modified_duration", "convexity", "dv01",
                     "settlement_amount_per_bond"]
STRESS_NOISE = frozenset({"max_round_trip_error", "batch_scalar_max_diff"})
CURVE_TENORS = (0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 40)


def _tables(bonds: list[TermSheet], schedules: dict[str, Schedule], curve: ZeroCurve,
            report: DataQualityReport) -> dict[str, list[list[Any]]]:
    return {
        "cashflows": [
            [ts.id, i + 1, f.accrual_start, f.accrual_end, f.payment_date, f.notional, f.rate,
             f.coupon, f.principal, f.regular]
            for ts in bonds for i, f in enumerate(schedules[ts.id].flows)],
        "curve": [[tn, curve.zero_rate(tn), math.expm1(curve.zero_rate(tn)), curve.discount(tn)]
                  for tn in CURVE_TENORS],
        "quotes_rejected": [[q.bond_id, q.timestamp, q.bid, q.ask, why.value, detail]
                            for q, why, detail in report.rejected],
    }


def _write_tables(out: Path, tables: dict[str, list[list[Any]]],
                  valuations: list[dict[str, Any]]) -> None:
    write_csv(out / "cashflows.csv",
              ["bond_id", "period", "accrual_start", "accrual_end", "payment_date", "notional",
               "rate", "coupon", "principal", "regular"], tables["cashflows"])
    write_csv(out / "curve.csv", ["tenor_years", "zero_rate_cc", "zero_rate_annual",
                                  "discount_factor"], tables["curve"])
    write_csv(out / "quotes_rejected.csv",
              ["bond_id", "timestamp", "bid", "ask", "reason", "detail"],
              tables["quotes_rejected"])
    write_csv(out / "valuations.csv", VALUATION_COLUMNS,
              [[v.get(c, "") for c in VALUATION_COLUMNS] for v in valuations])


def run(config_path: str | Path, out_dir: str | Path, *, stress_bonds: int | None = None,
        scalar_calls: int | None = None) -> dict[str, Any]:
    started = time.perf_counter()
    cfg = RunConfig.load(config_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ledger = InvariantLedger()
    timings: dict[str, float] = {}
    t = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal t
        now = time.perf_counter()
        timings[name], t = now - t, now

    if cfg.calendar_file is not None:
        register_calendar(HolidayCalendar.from_json(cfg.calendar_file))
    bonds = load_termsheets(cfg.termsheets)
    quotes = load_quotes(cfg.quotes)
    par = load_par_curve(cfg.par_curve)
    lap("load")

    schedules = _build_schedules(bonds, ledger)
    lap("schedules")

    curve = _build_curve(cfg.trade_date, par, ledger)
    lap("curve")

    market = _Market.build(cfg, bonds, schedules, curve)
    report = validate_quotes(
        quotes, as_of=cfg.as_of, known_bonds=set(market.by_id), check=cfg.quote_check,
        spread_of=market.spread_of, peer_group=market.peer_key,
    )
    lap("quotes")

    valuations = _valuations(bonds, market, _Marks.build(market, report), ledger)
    lap("valuation")

    issuance = _issuance(cfg, ledger)
    lap("issuance")

    n_stress = stress_bonds if stress_bonds is not None else cfg.stress_bonds
    stress, stress_ctx, stress_y = _stress(cfg, ledger, n_stress)
    lap("stress")

    calls = scalar_calls if scalar_calls is not None else cfg.scalar_calls
    benchmarks = {
        "environment": bench.environment(),
        "scalar": bench.scalar_latency(stress_ctx, stress_y.tolist(), calls),
        "batch": bench.batch_throughput(stress_ctx, stress_y),
    }
    lap("benchmarks")

    tables = _tables(bonds, schedules, curve, report)
    deterministic = {
        "valuations": valuations, "cashflows": tables["cashflows"], "curve": tables["curve"],
        "quotes_rejected": sorted(map(str, tables["quotes_rejected"])), "issuance": issuance,
        # error magnitudes near 1e-13 are rounding noise, so only their pass/fail
        # (already in the ledger) is part of the digest
        "stress": {k: v for k, v in stress.items() if k not in STRESS_NOISE},
        "invariants": {"checks": ledger.checks, "violations": ledger.violations},
    }
    output_digest = digest(deterministic)
    _write_tables(out, tables, valuations)
    summary = {
        "trade_date": cfg.trade_date, "as_of": cfg.as_of, "bonds": len(bonds),
        "quotes": report.counts(), "valuations": valuations, "issuance": issuance,
        "stress": stress,
        "invariants": {"total_checks": ledger.total, "by_name": ledger.checks,
                       "violations": ledger.violations, "max_errors": ledger.max_error},
        "benchmarks": benchmarks, "timings_seconds": timings,
        "output_digest_sha256": output_digest,
        "elapsed_seconds": time.perf_counter() - started,
    }
    write_json(out / "summary.json", summary)
    return summary


def format_summary(s: dict[str, Any]) -> str:
    lines = []
    lines.append(f"Bond pricing engine run, trade date {s['trade_date']}")
    lines.append("")
    lines.append(f"{'bond':<22}{'status':<10}{'source':<22}{'clean':>10}{'yield %':>9}"
                 f"{'Z bp':>8}{'ModDur':>8}")
    for v in s["valuations"]:
        stat = v["status"] if v["status"] in ("PRICED", "MATURED") else v["status"].split(":")[0]
        if v["status"] == "PRICED":
            # + 0.0 turns a rounded -0.0 into 0.0
            z = "" if v["z_spread_bp"] is None else f"{round(v['z_spread_bp'], 1) + 0.0:.1f}"
            lines.append(f"{v['id']:<22}{stat:<10}{v['source']:<22}{v['clean']:>10.4f}"
                         f"{v['yield'] * 100:>9.4f}{z:>8}{v['modified_duration']:>8.3f}")
        else:
            lines.append(f"{v['id']:<22}{stat:<10}")
    lines.append("")
    lines.append("Quotes: " + ", ".join(f"{k}={n}" for k, n in sorted(s["quotes"].items())))
    iss = s.get("issuance")
    if iss:
        ce = iss["constant_elasticity"]
        lines.append(
            f"Issuance {iss['bond']}: book {iss['book_total']:.1f} vs target "
            f"{iss['target_amount']:.0f} {iss['amount_unit']} ({iss['coverage_ratio']:.2f}x); "
            f"elasticity {ce['elasticity']:.1f} [95% CI {ce['ci95'][0]:.1f}, {ce['ci95'][1]:.1f}]")
        book = iss["book_cutoff"]["yield"]
        lines.append(
            f"  cut-off yield: model {iss['model_cutoff']['yield'] * 100:.3f}%, book "
            f"{'n/a' if book is None else f'{book * 100:.3f}%'}; demand moves "
            f"{iss['demand_change_per_bp_pct']:.2f}% per 1bp of yield")
    st = s["stress"]
    lines.append(f"Stress: {st['bonds']} random bonds, max round-trip yield error "
                 f"{st['max_round_trip_error']:.2e}, "
                 f"batch vs scalar {st['batch_scalar_max_diff']:.2e}")
    b = s["benchmarks"]
    sc = b["scalar"]
    lines.append(
        f"Latency (scalar): price p50 {sc['price_from_yield']['p50_us']:.1f}us "
        f"p99 {sc['price_from_yield']['p99_us']:.1f}us; yield p50 "
        f"{sc['yield_from_price']['p50_us']:.1f}us p99 {sc['yield_from_price']['p99_us']:.1f}us")
    lines.append(
        f"Throughput (batch, {b['batch']['bonds']} bonds): "
        f"{b['batch']['prices_per_second']:,.0f} prices/s, "
        f"{b['batch']['yields_per_second']:,.0f} yields/s")
    inv = s["invariants"]
    verdict = "ALL PASSED" if not inv["violations"] else f"{len(inv['violations'])} VIOLATED"
    lines.append(f"Invariants: {inv['total_checks']} checks, {verdict}")
    lines.append(f"Output digest (sha256): {s['output_digest_sha256']}")
    lines.append(f"Elapsed: {s['elapsed_seconds']:.1f}s")
    return "\n".join(lines)

