"""Command-line interface.

    bondengine run      [--config data/sample/run.json] [--out out]   end-to-end pipeline
    bondengine price    TERMSHEET.json --settle 2026-12-04 --yield 0.0712
    bondengine yield    TERMSHEET.json --settle 2026-12-04 --clean 101.25
    bondengine schedule TERMSHEET.json
    bondengine stress   --bonds 100000 --seed 7                      invariant stress run
    bondengine serve    [--host 0.0.0.0] [--port 8000]               HTTP API and UI

Exit codes: 0 success, 1 an invariant was violated, 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .batch import compile_book, price_batch, yield_batch
from .calendars import HolidayCalendar, register_calendar
from .errors import BondEngineError
from .io import read_json, to_jsonable
from .pipeline import format_summary, run
from .pricing import build_context, price_from_yield, risk_metrics, yield_floor, yield_from_price
from .schedule import build_schedule
from .synthetic import random_contexts
from .termsheet import termsheet_from_dict

DEFAULT_CALENDAR = Path(__file__).resolve().parents[2] / "data" / "calendars" / "IN.json"


def _load_calendar(path: str | None) -> None:
    cal_path = Path(path) if path else DEFAULT_CALENDAR
    if cal_path.exists():
        register_calendar(HolidayCalendar.from_json(cal_path))


def _print(obj: Any) -> None:
    print(json.dumps(to_jsonable(obj), indent=2, sort_keys=True))


def _cmd_run(args: argparse.Namespace) -> int:
    summary = run(args.config, args.out, stress_bonds=args.stress_bonds,
                  scalar_calls=args.scalar_calls)
    print(format_summary(summary))
    print(f"\nOutputs written to {Path(args.out).resolve()}")
    return 1 if summary["invariants"]["violations"] else 0


def _context(args: argparse.Namespace) -> Any:
    _load_calendar(args.calendar)
    ts = termsheet_from_dict(read_json(args.termsheet))
    return build_context(build_schedule(ts), date.fromisoformat(args.settle))


def _cmd_price(args: argparse.Namespace) -> int:
    ctx = _context(args)
    res = price_from_yield(ctx, args.yield_)
    _print({"price": res, "risk": risk_metrics(ctx, args.yield_), "accrued": ctx.accrued,
            "settlement_amount_per_bond": res.settlement_amount(ctx)})
    return 0


def _cmd_yield(args: argparse.Namespace) -> int:
    ctx = _context(args)
    y = yield_from_price(ctx, args.clean)
    _print({"yield": y, "price": price_from_yield(ctx, y), "risk": risk_metrics(ctx, y)})
    return 0


def _cmd_schedule(args: argparse.Namespace) -> int:
    _load_calendar(args.calendar)
    sched = build_schedule(termsheet_from_dict(read_json(args.termsheet)))
    _print(list(sched.flows))
    return 0


def _cmd_stress(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    pairs = list(random_contexts(args.seed, args.bonds))
    t1 = time.perf_counter()
    contexts = [c for c, _ in pairs]
    yields = np.array([max(y, yield_floor(c) + 0.02) for c, y in pairs])
    book = compile_book(contexts)
    clean = price_batch(book, yields)
    t2 = time.perf_counter()
    solved = yield_batch(book, clean)
    t3 = time.perf_counter()
    usable = clean > 1e-6
    err = np.abs(solved.yields - yields)[usable]
    mono = bool(np.all(price_batch(book, yields + 1e-3)[usable] < clean[usable]))
    ok = bool(err.max() <= 1e-9 and mono and solved.solved[usable].all())
    _print({
        "bonds": args.bonds, "seed": args.seed, "usable": int(usable.sum()),
        "max_round_trip_yield_error": float(err.max()), "price_monotone_in_yield": mono,
        "all_solved": bool(solved.solved[usable].all()),
        "seconds": {"build_contexts": t1 - t0, "price_batch": t2 - t1, "yield_batch": t3 - t2},
        "verdict": "PASS" if ok else "FAIL",
    })
    return 0 if ok else 1


def _cmd_serve(args: argparse.Namespace) -> int:  # pragma: no cover - starts a server
    import uvicorn  # noqa: PLC0415 - imported only when serving, keeps every other command fast

    _load_calendar(args.calendar)
    uvicorn.run("bondengine.api:app", host=args.host, port=args.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bondengine", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="end-to-end pipeline on a run configuration")
    p.add_argument("--config", default="data/sample/run.json")
    p.add_argument("--out", default="out")
    p.add_argument("--stress-bonds", type=int, default=None)
    p.add_argument("--scalar-calls", type=int, default=None)
    p.set_defaults(func=_cmd_run)

    for name, func in (("price", _cmd_price), ("yield", _cmd_yield)):
        p = sub.add_parser(name, help=f"{name} one bond")
        p.add_argument("termsheet")
        p.add_argument("--settle", required=True)
        p.add_argument("--calendar", default=None)
        if name == "price":
            p.add_argument("--yield", dest="yield_", type=float, required=True)
        else:
            p.add_argument("--clean", type=float, required=True)
        p.set_defaults(func=func)

    p = sub.add_parser("schedule", help="print a bond's cash-flow schedule")
    p.add_argument("termsheet")
    p.add_argument("--calendar", default=None)
    p.set_defaults(func=_cmd_schedule)

    p = sub.add_parser("stress", help="random-bond invariant stress run")
    p.add_argument("--bonds", type=int, default=20000)
    p.add_argument("--seed", type=int, default=7)
    p.set_defaults(func=_cmd_stress)

    p = sub.add_parser("serve", help="start the HTTP API and web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--calendar", default=None)
    p.set_defaults(func=_cmd_serve)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        code: int = args.func(args)
    except BondEngineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
