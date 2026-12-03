# High-Precision Bond Pricing Engine

Problem 1 of the Yubi Engineering Campus Challenge.

A deterministic bond pricing engine for Indian and global fixed income. It builds
cash-flow schedules from term-sheet rules, prices bonds from yields and solves yields
from prices, values bonds off a bootstrapped zero curve, screens market quotes, and
estimates the price elasticity of investor demand from a book-building order book.
A vectorised batch path prices 1–2.4 million bonds per second and solves 55–134
thousand yields per second on one core (a laptop and a GitHub runner respectively).

[![ci](https://github.com/Ryzuuuu/yubi-challenge-neelabja/actions/workflows/ci.yml/badge.svg)](https://github.com/Ryzuuuu/yubi-challenge-neelabja/actions/workflows/ci.yml)

## Run it (one command)

```bash
make run
```

`make run` builds the Docker image and runs the full pipeline on the bundled sample
data. On a GitHub runner it takes about 15 seconds, cold build included, and CI fails
the build if it takes longer than 180 seconds. Results go to `./out`.

Without `make` (for example on Windows with Docker Desktop):

```bash
docker build -t bondengine . && docker run --rm -v "$PWD/out:/app/out" bondengine
```

```powershell
docker build -t bondengine . ; docker run --rm -v "${PWD}/out:/app/out" bondengine
```

Without Docker (Python 3.11):

```bash
python -m pip install --require-hashes --no-deps -r requirements-dev.lock
PYTHONPATH=src python -m bondengine run --config data/sample/run.json --out out
```

Exit codes: 0 when every invariant holds, 1 if any is violated, 2 for bad input.

### What the run prints (abridged)

```
bond                  status    source                     clean  yield %    Z bp  ModDur
GS-718-2033           PRICED    MARKET_MID              104.2674   6.3793     0.0   5.132
NCD-AAA-780-2028      PRICED    MARKET_MID              101.3354   6.9462    82.0   1.613
NCD-AAA-810-2031      PRICED    MATRIX:AAA              103.2653   7.2337    82.0   3.743
NCD-AMORT-975-2030    PRICED    MARKET_MID              100.3477   9.5336   314.0   1.735
TB-364-2027           PRICED    MATRIX:SOV               96.6958   5.7743     1.0   0.572
SEBI-XYZ-2025         MATURED
...
Quotes: CROSSED=1, FUTURE_TIMESTAMP=1, INVALID_PRICE=1, OUTLIER=1, STALE=1, SUPERSEDED=1, UNKNOWN_BOND=1, WIDE_SPREAD=1, accepted=15
Issuance NEW-AAA-2031: book 1752.8 vs target 500 INR crore (3.51x); elasticity -150.5 [95% CI -181.5, -119.5]
  cut-off yield: model 7.456%, book 7.430%; demand moves 6.11% per 1bp of yield
Stress: 5000 random bonds, max round-trip yield error 5.75e-13, batch vs scalar 5.68e-14
Invariants: 148 checks, ALL PASSED
Output digest (sha256): 92f186af464683df99f8eb914cbff7e2207b18854d26b13e94707a91ebec64ba
```

### Outputs (`./out`)

| File | Contents |
|---|---|
| `summary.json` | Everything below, plus the issuance analysis, stress results, invariant counts, benchmarks with their environment, stage timings and the output digest |
| `valuations.csv` | Per bond: status, price source, clean, dirty, accrued, yield, Z-spread, modified duration, convexity, DV01, settlement amount per bond |
| `cashflows.csv` | Every generated cash flow: accrual period, payment date, notional, rate, coupon, principal |
| `curve.csv` | Bootstrapped zero curve: continuous and annual zero rates, discount factors |
| `quotes_rejected.csv` | Each rejected quote with its reason code and detail |

The output digest is a SHA-256 of the deterministic part of the output (everything
except timings and benchmarks, floats to 12 significant digits). CI checks that two
Docker runs agree, and that Linux, Windows and macOS all produce the digest above.

## Other commands

```bash
make test          # 224 tests: unit, Excel/SEBI parity, Hypothesis properties, end to end
make lint          # ruff
make typecheck     # mypy --strict
make docker-test   # the test suite inside the pinned image
make stress        # 20,000 random bonds through the scalar and batch engines
make serve         # HTTP API and web UI on http://127.0.0.1:8000 (make serve-docker for Docker)
```

Single bonds from the command line (with `PYTHONPATH=src`, or inside the image):

```bash
python -m bondengine schedule data/examples/sebi_xyz_2025.json
python -m bondengine price data/examples/ncd_aaa_2028.json --settle 2026-12-04 --yield 0.0712
python -m bondengine yield data/examples/ncd_aaa_2028.json --settle 2026-12-04 --clean 101.25
```

HTTP API (stateless FastAPI; interactive docs at `/docs`):

| Method and path | Purpose |
|---|---|
| `GET /` | Web UI: term-sheet form, price or yield, risk metrics, cash-flow table |
| `GET /health` | Liveness and version |
| `POST /v1/schedule` | `{"termsheet": {...}}` → cash flows |
| `POST /v1/price` | Term sheet, `settlement_date` or `trade_date`, and exactly one of `yield` or `clean_price` → prices, accrued, risk, settlement amount, flows |
| `POST /v1/batch/yields` | Up to 10,000 `{termsheet, settlement_date, clean_price}` items → yields from the vectorised solver |

Engine errors return HTTP 422 listing every validation problem, not just the first.

## Architecture

```
 JSON / CSV ──► io (strict parsing) ──► TermSheet (frozen, validated)
                                             │
            dates · calendars · daycount ──► schedule ──► CashFlow list
                                             │
              ┌──────────────────────────────┼─────────────────────────────┐
              ▼                              ▼                             ▼
     pricing (scalar)                 curve (bootstrap,              batch (NumPy,
     price ⇄ yield, accrued,          Z-spread)                      vectorised solver)
     risk                                    ▲
              │                       marketdata (quote checks)            │
              ▼                                                            ▼
     ┌───────────────────────────────────────────────────────────────────────────┐
     │ pipeline: run end to end, check invariants, benchmark, write outputs      │
     └───────────────────────────────────────────────────────────────────────────┘
              │                              │                             │
             cli                     api + static UI                 demand (elasticity)
```

Each box is one module in `src/bondengine/`. Lower layers never import upper ones.

| Module | Responsibility |
|---|---|
| `dates`, `calendars` | Month arithmetic with the end-of-month rule. Holiday calendars: Indian Sundays and 2nd/4th Saturdays are computed by rule, gazetted holidays come from JSON. Five business-day conventions |
| `daycount` | Ten conventions as exact `Fraction`s: 30/360 US, 30E/360, 30E/360 ISDA, ACT/360, ACT/365F, ACT/364, ACT/ACT ISDA, ICMA, AFB, and SEBI Actual/Actual |
| `termsheet` | The bond contract. Validation reports every problem at once. Market presets: `INR_CORPORATE`, `INR_GSEC`, `INR_TBILL`, `US_TREASURY`, `EXCEL` |
| `schedule` | Coupon dates rolled backward from maturity on a fixed grid. Short or long stubs, step-ups, amortisation, redemption premium. Accrual dates stay unadjusted; payment dates are adjusted |
| `pricing` | Accrued interest (including ex-interest), price from yield under four yield conventions, safeguarded Newton yield solver, duration, convexity, DV01 |
| `curve` | Zero curve with log-linear discount factors, bootstrapped from par yields; Z-spread solver |
| `marketdata` | Quote screening with reason codes; robust (median/MAD) outlier test within rating peer groups |
| `demand` | Constant-elasticity and linear demand fits with t-intervals, cumulative book, cut-off yield, revenue-maximising price |
| `batch` | Bonds grouped by yield convention and cash-flow count, priced and solved as NumPy arrays |
| `pipeline`, `cli`, `api` | Orchestration, command line, HTTP |

The detailed design (requirements mapping, Indian market rules, numerics, the full
invariant list and edge cases) is in [docs/DESIGN.md](docs/DESIGN.md).

## Execution flow of `make run`

1. **Load** the Indian holiday calendar, 23 term sheets, 23 quotes, the G-Sec par
   curve and the issuance order book. Unknown fields are errors, never silently dropped.
2. **Schedules.** Build every bond's cash flows from its rules. Check that principal
   repaid equals face value plus premium, and that payment dates strictly increase.
3. **Curve.** Bootstrap the zero curve and check it reprices every input par bond to
   100 within 1e-8.
4. **Quotes.** Reject crossed, stale, future-dated, superseded, wide, non-positive and
   unknown-bond quotes, then outliers whose Z-spread is far from their rating peers.
5. **Valuation.** Use the market mid where a clean quote survived; otherwise use matrix
   pricing at the median Z-spread of the bond's rating peers. Compute yield, risk,
   Z-spread and settlement cash, and check every valued bond against the invariants.
6. **Issuance.** Fit the price elasticity of demand to the book. Find the cut-off yield
   for the target size and the revenue-maximising price inside the issuer's bounds.
7. **Stress.** Run 5,000 seeded random bonds through the batch engine and check round
   trip, monotonicity, and batch against scalar.
8. **Benchmarks, outputs, digest.**

## Correctness

* **Parity with published references:**
  * Excel's documented `PRICE`, `YIELD`, `DURATION`, `MDURATION` and `ACCRINT` examples.
  * The SEBI circular's worked example (XYZ Ltd 8.95% 2020–2025): every date and amount,
    including the leap-year coupon and the holiday shifts.
  * The ISDA ACT/ACT memo cases.
  * A 364-day T-bill.
* **Invariants as property tests** (Hypothesis, random term sheets and dates):
  * Round trip within 1e-10.
  * Price strictly decreasing and convex in yield.
  * Dirty = clean + accrued, with accrued inside its bounds.
  * Principal conservation and day-count additivity.
  * Pull to par.
  * DV01 against finite differences.
  * Batch equals scalar.

  CI runs them with more examples than the local default.
* **Money is `Decimal`** (34 digits), rounded to paise only at settlement. Discounting
  is float64 summed with `math.fsum`, so the order of cash flows cannot change the
  result.

## Reproducibility

* Python 3.11, with the base image pinned by digest
  (`python:3.11.18-slim-bookworm@sha256:ef56ae98…`).
* Every direct and transitive dependency is pinned with hashes in `requirements.lock`
  and `requirements-dev.lock`, and installed with `--require-hashes`. `make lock`
  regenerates them.
* GitHub Actions are pinned to commit SHAs.
* Pricing uses no wall clock and no unseeded randomness. Synthetic data uses a fixed
  PCG64 seed.

## Repository layout

```
src/bondengine/     engine modules and static/index.html (web UI)
tests/              224 tests
data/sample/        sample run: term sheets, quotes, par curve, issuance book, run.json
data/calendars/     Indian banking calendar
data/examples/      single-bond term sheets for the CLI
docs/DESIGN.md      design document
scripts/            sample-quote generator
SUBMISSION.md       write-up
Dockerfile, Makefile, .github/workflows/ci.yml
```
