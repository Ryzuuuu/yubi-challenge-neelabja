"""End-to-end: the pipeline and CLI on the sample data."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bondengine.cli import main
from bondengine.io import canonical_json, digest
from bondengine.pipeline import format_summary, run
from bondengine.pricing import PriceResult

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "data" / "sample" / "run.json"


@pytest.fixture(scope="module")
def summary(tmp_path_factory: pytest.TempPathFactory) -> dict:  # type: ignore[type-arg]
    out = tmp_path_factory.mktemp("run1")
    return run(CONFIG, out, stress_bonds=400, scalar_calls=50) | {"_out": out}


def test_every_invariant_holds(summary: dict) -> None:  # type: ignore[type-arg]
    assert summary["invariants"]["violations"] == []
    assert summary["invariants"]["total_checks"] > 100


def test_each_bad_quote_is_caught_with_its_reason(summary: dict) -> None:  # type: ignore[type-arg]
    counts = summary["quotes"]
    for reason in ("CROSSED", "STALE", "FUTURE_TIMESTAMP", "UNKNOWN_BOND", "INVALID_PRICE",
                   "WIDE_SPREAD", "SUPERSEDED", "OUTLIER"):
        assert counts.get(reason) == 1, reason


def test_valuation_statuses(summary: dict) -> None:  # type: ignore[type-arg]
    by_id = {v["id"]: v for v in summary["valuations"]}
    assert by_id["SEBI-XYZ-2025"]["status"] == "MATURED"
    assert by_id["NCD-AAA-810-2031"]["source"] == "MATRIX:AAA"  # fat-finger replaced
    assert by_id["GS-718-2033"]["source"] == "MARKET_MID"
    priced = [v for v in summary["valuations"] if v["status"] == "PRICED"]
    assert len(priced) == 21
    for v in priced:
        assert v["clean"] > 0 and v["modified_duration"] > 0


def test_issuance_answers_are_consistent(summary: dict) -> None:  # type: ignore[type-arg]
    iss = summary["issuance"]
    assert iss["coverage_ratio"] > 1
    assert iss["constant_elasticity"]["elasticity"] < 0
    low, high = iss["constant_elasticity"]["ci95"]
    assert low < iss["constant_elasticity"]["elasticity"] < high
    assert 0.06 < iss["model_cutoff"]["yield"] < 0.09


def test_outputs_written(summary: dict) -> None:  # type: ignore[type-arg]
    out: Path = summary["_out"]
    for name in ("summary.json", "valuations.csv", "cashflows.csv", "curve.csv",
                 "quotes_rejected.csv"):
        assert (out / name).stat().st_size > 0
    data = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert data["output_digest_sha256"] == summary["output_digest_sha256"]


def test_run_is_deterministic(summary: dict, tmp_path: Path) -> None:  # type: ignore[type-arg]
    again = run(CONFIG, tmp_path, stress_bonds=400, scalar_calls=50)
    assert again["output_digest_sha256"] == summary["output_digest_sha256"]


def test_summary_formats(summary: dict) -> None:  # type: ignore[type-arg]
    text = format_summary(summary)
    assert "ALL PASSED" in text
    assert "Output digest" in text


@pytest.fixture()
def gsec_file(tmp_path: Path) -> Path:
    path = tmp_path / "gsec.json"
    path.write_text(json.dumps({
        "id": "GS", "market": "INR_GSEC", "issue_date": "2024-04-15",
        "maturity_date": "2034-04-15", "coupon_rate": "0.0718"}), encoding="utf-8")
    return path


def test_cli_price_and_yield(gsec_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["price", str(gsec_file), "--settle", "2026-12-04", "--yield", "0.07"]) == 0
    priced = json.loads(capsys.readouterr().out)
    clean = priced["price"]["clean"]
    assert main(["yield", str(gsec_file), "--settle", "2026-12-04", "--clean", str(clean)]) == 0
    assert json.loads(capsys.readouterr().out)["yield"] == pytest.approx(0.07, abs=1e-12)


def test_cli_schedule(gsec_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schedule", str(gsec_file)]) == 0
    flows = json.loads(capsys.readouterr().out)
    assert len(flows) == 20


def test_cli_stress(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["stress", "--bonds", "300", "--seed", "3"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "PASS"


def test_cli_bad_input_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"id": "X", "market": "INR_GSEC", "issue_date": "2030-01-01",
                               "maturity_date": "2020-01-01", "coupon_rate": 0.07}),
                   encoding="utf-8")
    assert main(["schedule", str(bad)]) == 2
    assert "maturity_date" in capsys.readouterr().err
    assert main(["schedule", str(tmp_path / "missing.json")]) == 2


def test_digest_ignores_last_bit_float_noise() -> None:
    # 0.1 + 0.2 and 0.3 differ only in the last bit, as libm results do across platforms
    assert digest({"x": [0.1 + 0.2]}) == digest({"x": [0.3]})
    assert digest({"x": [0.3]}) != digest({"x": [0.3000000001]})


def test_keyword_dodging_field_names_serialise_cleanly() -> None:
    assert canonical_json(PriceResult(1.0, 1.0, 0.0, 0.07)) == (
        '{"accrued":0.0,"clean":1.0,"dirty":1.0,"yield":0.07}')
