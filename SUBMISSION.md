# Submission

**Problem Number & Title:** Problem 1 – High-Precision Bond Pricing Engine\
**Candidate Name:** Neelabja Mukhopadhyay\
**Institution & Roll Identifier:** VIT Bhopal | 23BCE11053\
**GitHub Link:** https://github.com/Ryzuuuu/yubi-challenge-neelabja\
**Target Commit Hash:** 38c236b1252e89b3967853432a77197df4e0c5d3

## 1. Problem Definition

Price bonds deterministically and fast: cash flows generated from term-sheet rules
(frequencies, day counts, calendars, stubs, step-ups, amortisation), price-yield
conversion, market-data valuation, and price elasticity of demand.

## 2. Solution Approach with Use Case

A debt-desk analyst runs `make run`:

1. Loads term sheets, quotes, the G-Sec par curve and an issuance order book.
2. Sees bad quotes rejected with reason codes; unquoted bonds get their rating peers'
   median Z-spread.
3. Reads yield, duration, DV01 and settlement cash per bond, plus the new issue's demand
   elasticity, cut-off yield and revenue-maximising price.

Trade-offs: exact `Fraction`/`Decimal` schedules cost speed but end rounding disputes.
Keeping a scalar reference engine beside a NumPy batch engine means more code, but each
checks the other (they agree to 6e-14).

## 3. UI Design

**Tenor**, a web dashboard (`make serve`). It is plain HTML, CSS and JavaScript in `src/bondengine/static/`, and every number comes from `POST /v1/price`:
* Term-sheet form with market presets, price from yield or yield from price, explicit Calculate (edited inputs are flagged until re-priced), and a JSON editor that rejects unknown fields.
* KPI cards, a pricing breakdown, and a price–yield curve built from 13 engine prices across ±300 bp.
* A draggable rate slider that splits each move into duration and convexity, in ₹ per bond.
* A settlement-date slider that shows accrued interest resetting, going negative ex-interest, and pull to par.
* Rate-shock table, cash-flow donut, risk meter, cash-flow timeline, and a schedule with CSV export.

The CLI and REST API list every input problem at once; the UI shows them and greys out stale results.

## 4. System Architecture & Technical Approach

Layers, bottom up: io, termsheet, dates/calendars/daycount, schedule, pricing/curve/batch,
pipeline, CLI/API.

Dirty price is `P(y) = Σ CFᵢ·DF(tᵢ)`. DF is periodic `(1+y/f)^(−f·tᵢ)`, Indian corporate
`(1+y)^(−dᵢ/365)`, continuous, or simple. Accrued interest is `C·A/(A+DSC)`. A SEBI
coupon is `N·r·days/D`, where D is 366 if 29 February falls in the year ending on the
period end, else 365.

Price is decreasing and convex in yield, so the solver takes Newton steps inside a
bracket, falling back to bisection; it always terminates. The curve uses log-linear
discount factors bootstrapped from par yields, and the Z-spread solves
`Σ CF·DF(t)·e^(−zt) = P`. Demand is an OLS fit of `ln Q = a + e·ln P` with Student-t
intervals.

Data structures: frozen dataclasses throughout. Batch arrays are padded in power-of-two
buckets by cash-flow count.

## 5. Invariants, Concurrency & Edge Conditions

Invariants, property-tested and re-checked at runtime (148 checks per sample run):
round trip within 1e-10; price strictly decreasing and convex; dirty = clean + accrued;
principal conserved; day-count additivity; pull to par; DV01 matches finite differences;
batch equals scalar.

Concurrency: pricing is pure over immutable inputs; the API is stateless and scales
horizontally. `math.fsum` and two-pass quote screening make results independent of
input order. CI checks that the output digest is identical on Linux, Windows and macOS.

Edge conditions handled:
ex-interest settlement (negative accrued); settlement on coupon, record or maturity
dates; 29 February under each 30/360 variant; negative and extreme yields; unattainable
prices (`NoSolutionError`); NaN, crossed, stale and outlier quotes; holidays on payment
dates.

## 6. Empirical Benchmarks

* Laptop¹: price p50/p99 17.8/174 µs; yield 126/1513 µs; batch 917k prices/s and 60k
  yields/s; pipeline 8.6 s.
* CI²: price 7.8/72 µs; yield 55/719 µs; batch 2.36M prices/s and 134k yields/s;
  pipeline 3.7 s.

Batch: 5,000 random bonds. CI `make run`, cold build included: 15 s. Worst round-trip
error: 5.75e-13. Excel's `PRICE`, `YIELD`, `DURATION` and `MDURATION` examples match to
every published digit; the SEBI circular's table is reproduced exactly.

¹ Intel, 12 logical CPUs, Windows 11, Python 3.11.0, NumPy 2.4.6, single thread.
² GitHub ubuntu-24.04 runner, Docker python:3.11.18-slim.

## 7. Trade-Off Analysis & Scalability Limits

The bottleneck at 10× is building schedules in exact arithmetic: about 1.4 ms per bond,
roughly 85% of run time, so 50,000 bonds would take about 70 s on one thread.
Remediation: cache schedules by term-sheet hash (they change only on corporate actions)
and build them in parallel processes, since the functions are pure.

Padded batch arrays for 500k bonds of 25 flows need about 200 MB; beyond that, stream in
chunks. API batches are capped at 10,000 items and the service scales out behind a load
balancer. Callable bonds (option-adjusted pricing) are out of scope.

## 8. AI Assistance Audit Log

Tool: Claude Code (Claude Opus) for convention research, code, tests and documentation.
Parity and property tests gated every output.

**Flaw 1: a recalled reference was wrong.** The assistant gave Excel's `MDURATION`
example the `YIELD` example's dates.
* Diagnosis: the parity test returned 5.9738, not 5.73567. Recomputing by hand confirmed
  the documented dates are 2008-01-01 to 2016-01-01.
* Fix: corrected inputs; recalled references are now always recomputed independently.

**Flaw 2: the first `period_fraction` was unbounded.** It copied Excel's `A/E` with a
nominal E (360/f).
* Diagnosis: Hypothesis found an ACT/360 bond spanning leap year 2000 with A/E > 1:
  negative time to the next coupon, so a zero-coupon bond priced above par a day before
  maturity.
* Fix: `A/(A+DSC)` is bounded to [0, 1] and still matches Excel on regular dates.
