"""Reading inputs and writing outputs.

Numbers in JSON are parsed straight to :class:`~decimal.Decimal` so a coupon of 0.0895
never passes through binary floating point. CSV readers check headers exactly and
report the line number of any bad row. Output JSON is canonical (sorted keys, fixed
separators) so its SHA-256 digest is stable across runs and machines.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import Any

from .curve import ParInstrument
from .errors import ValidationError
from .marketdata import Quote
from .termsheet import TermSheet, termsheet_from_dict


def read_json(path: str | Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{path}: invalid JSON at line {exc.lineno}: {exc.msg}") from exc


def load_termsheets(path: str | Path) -> list[TermSheet]:
    raw = read_json(path)
    if not isinstance(raw, list):
        raise ValidationError(f"{path}: expected a JSON array of term sheets")
    out: list[TermSheet] = []
    problems: list[str] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        try:
            ts = termsheet_from_dict(item)
        except ValidationError as exc:
            problems.extend(f"{path}[{i}]: {p}" for p in exc.problems)
            continue
        if ts.id in seen:
            problems.append(f"{path}[{i}]: duplicate id {ts.id!r}")
            continue
        seen.add(ts.id)
        out.append(ts)
    if problems:
        raise ValidationError(problems)
    return out


def _read_csv(path: str | Path, header: Sequence[str]) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames is None or list(reader.fieldnames) != list(header):
            raise ValidationError(f"{path}: expected header {','.join(header)}, "
                                  f"got {','.join(reader.fieldnames or [])}")
        return list(reader)


def _float(path: str | Path, line: int, name: str, text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise ValidationError(f"{path}:{line}: {name} is not a number: {text!r}") from None


def load_quotes(path: str | Path) -> list[Quote]:
    """CSV ``bond_id,timestamp,bid,ask``. Non-finite numbers are kept for validation to
    reject with a reason; unparseable text is an input error."""
    rows = _read_csv(path, ["bond_id", "timestamp", "bid", "ask"])
    out: list[Quote] = []
    for line, row in enumerate(rows, start=2):
        try:
            ts = datetime.fromisoformat(row["timestamp"])
        except ValueError:
            raise ValidationError(f"{path}:{line}: bad timestamp {row['timestamp']!r}") from None
        out.append(Quote(row["bond_id"].strip(), ts, _float(path, line, "bid", row["bid"]),
                         _float(path, line, "ask", row["ask"])))
    return out


def load_par_curve(path: str | Path) -> list[ParInstrument]:
    rows = _read_csv(path, ["tenor_years", "par_yield", "frequency"])
    out = []
    for line, row in enumerate(rows, start=2):
        freq = row["frequency"].strip()
        if not freq.isdigit():
            raise ValidationError(f"{path}:{line}: frequency must be an integer")
        out.append(ParInstrument(_float(path, line, "tenor_years", row["tenor_years"]),
                                 _float(path, line, "par_yield", row["par_yield"]), int(freq)))
    return out


def load_book(path: str | Path) -> list[tuple[float, float]]:
    """CSV ``investor,yield,amount``: book-building bids (yield as a decimal)."""
    rows = _read_csv(path, ["investor", "yield", "amount"])
    return [(_float(path, i, "yield", r["yield"]), _float(path, i, "amount", r["amount"]))
            for i, r in enumerate(rows, start=2)]


def to_jsonable(obj: Any) -> Any:
    """Convert engine values to JSON-safe primitives, deterministically."""
    if isinstance(obj, (str, bool)) or obj is None:
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return None
        return obj
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, Fraction):
        return f"{obj.numerator}/{obj.denominator}"
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if hasattr(obj, "__dataclass_fields__"):
        # a trailing underscore only dodges a Python keyword (yield_ -> "yield")
        return {k.rstrip("_"): to_jsonable(getattr(obj, k)) for k in obj.__dataclass_fields__}
    raise TypeError(f"cannot serialise {type(obj).__name__}")


DIGEST_SIGNIFICANT_DIGITS = 12


def _round_floats(obj: Any, digits: int) -> Any:
    if isinstance(obj, float):
        return float(f"{obj:.{digits}g}")
    if isinstance(obj, dict):
        return {k: _round_floats(v, digits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_floats(v, digits) for v in obj]
    return obj


def canonical_json(obj: Any, *, significant_digits: int | None = None) -> str:
    data = to_jsonable(obj)
    if significant_digits is not None:
        data = _round_floats(data, significant_digits)
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def digest(obj: Any) -> str:
    """SHA-256 of the canonical JSON, floats cut to 12 significant digits.

    Platform maths libraries may differ in the last bit of exp/log/expm1, which is
    about the 16th significant digit. Rounding to 12 keeps the digest identical across
    operating systems while still catching any change a user could see.
    """
    text = canonical_json(obj, significant_digits=DIGEST_SIGNIFICANT_DIGITS)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def write_json(path: str | Path, obj: Any) -> None:
    Path(path).write_text(
        json.dumps(to_jsonable(obj), sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def write_csv(path: str | Path, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    with Path(path).open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            writer.writerow([to_jsonable(v) if not isinstance(v, str) else v for v in row])
