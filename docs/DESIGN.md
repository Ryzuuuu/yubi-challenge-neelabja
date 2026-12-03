# Design: High-Precision Bond Pricing Engine

Problem 1 of the Yubi Engineering Campus Challenge. This document is the plan the code
follows. `SUBMISSION.md` is the short write-up; this file holds the detail behind it.

## 1. What the engine must do

| Requirement (from the brief) | What it means here |
|---|---|
| Deterministic | Same inputs give bit-identical outputs. No wall clock, no randomness, no thread-order dependent sums inside pricing. The run prints a SHA-256 digest of its canonical output so two runs can be compared. |
| High throughput | A vectorised batch path prices and solves yields for 10^5+ bonds per second on one core, with results that agree with the scalar reference path. |
| Market data | Load quotes, reject bad ones (crossed, stale, non-positive, outliers), bootstrap a zero curve from benchmark par yields, price off the curve and solve Z-spreads. |
| Term-sheet conventions | Coupon frequency, step-up coupons, amortising redemptions, redemption premium, irregular first/last coupons, end-of-month rule, business-day conventions, holiday calendars, record date (ex-interest), settlement lag. |
| Day-count fractions | 30/360 US, 30E/360, 30E/360 ISDA, ACT/360, ACT/365F, ACT/364, ACT/ACT ISDA, ACT/ACT ICMA, ACT/ACT AFB, and the Indian SEBI Actual/Actual rule. |
| Cash-flow schedules | Generated from rules (backward from maturity by default), never typed in. Accrual dates stay unadjusted; payment dates follow the calendar. |
| Price elasticity of demand | Two readings, both implemented: (a) the bond's price sensitivity to yield (duration, convexity, DV01, yield elasticity of price); (b) the economic elasticity of investor demand to price, fitted from order-book or book-building data, with a confidence interval and a revenue-maximising price inside bounds. |

## 2. Indian market rules the engine encodes

Yubi's book is Indian debt, so the defaults follow Indian practice:

* **SEBI Actual/Actual** (SEBI NCS operational circular, Chapter III; earlier CIR/IMD/DF-1/122/2016):
  interest = principal x rate x days / denominator, where the denominator is 366 when
  29 February falls in the year ending on the period end date, else 365. This holds for
  annual, half-yearly, quarterly and monthly coupons, so half-yearly coupons are not
  equal amounts.
* **Coupon date on a holiday**: paid on the next working day, but interest is still
  computed to the original date and later dates keep the original schedule.
* **Maturity on a holiday**: redemption and the last coupon are paid on the previous
  working day.
* **Banking calendar**: Sundays, the 2nd and 4th Saturday of each month, plus listed
  gazetted holidays. The Saturday rule is computed, not looked up.
* **Record date**: 15 calendar days before a payment by default. A buyer settling after
  the record date does not receive that coupon, so accrued interest is negative.
* **Corporate bond yield**: XIRR style, annual compounding on ACT/365 time to each
  actual payment date.
* **G-Secs**: 30/360, half-yearly coupons, yield quoted with half-yearly compounding.
* **Settlement**: T+1 by default, rolled on the calendar.

The SEBI circular's own worked example (XYZ Limited, 8.95%, 2020-2025) is a test: the
engine must reproduce every payment date and amount in its table.

## 3. Architecture

```
            +-------------------+       +------------------+
 JSON/CSV ->| io (strict parse) |------>| TermSheet        |  frozen, validated
            +-------------------+       +--------+---------+
                                                 |
          calendars + daycount + dates           v
                 ^                      +------------------+
                 +----------------------| schedule         |  CashFlow list
                                        +--------+---------+
                                                 |
          +----------------------+---------------+----------------+
          v                      v                                v
 +----------------+    +-------------------+             +----------------+
 | pricing        |    | curve             |             | batch          |
 | price <-> yield|    | bootstrap, Z-spr. |             | numpy, vector  |
 | accrued, risk  |    +-------------------+             | Newton+bisect  |
 +-------+--------+              ^                       +-------+--------+
         |               +-------+--------+                      |
         |               | marketdata     |                      |
         |               | quote checks   |                      |
         |               +----------------+                      |
         v                                                       v
 +---------------------------------------------------------------------+
 | pipeline: run end to end, self-check invariants, benchmark, report  |
 +---------------------------------------------------------------------+
         |                         |                         |
       cli                        api (FastAPI)            demand
                                  + static UI              (elasticity)
```

Each box is one module under `src/bondengine/`. Lower layers never import upper ones.

## 4. Numerical method

* **Money in `Decimal`, discounting in binary float.** Coupon amounts, accrued interest
  in rupees and settlement amounts are `Decimal` with an explicit rounding mode.
  Discount factors need powers and exponentials, so they use float64. Sums use
  `math.fsum` (exactly rounded), so the order of cash flows cannot change the result.
* **Price from yield.** Dirty price = sum of CF_i x DF(t_i). Four yield conventions:
  periodic (street/ICMA, with the optional simple-interest final period that Excel and
  US street convention use), annual ACT/365 (XIRR, Indian corporates), continuous,
  and simple (money market).
* **Yield from price.** Price is strictly decreasing and convex in yield when all cash
  flows are positive, so the root is unique. The solver keeps a bracket that always
  contains it, takes Newton steps with the analytic derivative, and falls back to
  bisection whenever a step leaves the bracket or fails to shrink the error. It always
  terminates; prices outside the attainable range raise `NoSolutionError`.
* **Curve.** Zero curve with log-linear interpolation on discount factors (positive
  forwards, no overshoot), bootstrapped sequentially from par bonds.
* **Demand elasticity.** Constant-elasticity model ln Q = a + e ln P fitted by OLS with
  standard errors, R^2 and a 95% interval; arc elasticity for two points; the
  revenue-maximising price inside the issuer's bounds follows from the sign of 1 + e.

## 5. Invariants (each one is a test)

1. Round trip: yield(price(y)) = y to 1e-10 for random bonds and yields.
2. Monotonic: price strictly decreases as yield rises.
3. Convexity > 0 for option-free bonds.
4. Dirty = clean + accrued exactly.
5. Accrued lies in [0, coupon], or (-coupon, 0] inside the ex-interest window.
6. Principal repaid = face value (amortisation conserves notional).
7. Schedule dates strictly increase; every payment date is a business day; the last
   accrual end is the maturity date.
8. A bond priced at a yield equal to its coupon on a coupon date is at par (periodic).
9. Pull to par: clean price tends to redemption as settlement nears maturity.
10. Additivity: yf(a, b) + yf(b, c) = yf(a, c) for ACT/360, ACT/365F, ACT/ACT ISDA.
11. Determinism: two runs give the same output digest; batch matches scalar to 1e-10.
12. DV01 matches a central finite difference.

## 6. Edge and adversarial inputs (tested)

Settlement on a coupon date, on the record date, after it, on or after maturity, before
issue; 29 February and month-end dates under each 30/360 variant; negative and very high
yields; zero-coupon and single-period bonds; prices that no yield can produce;
NaN/infinite/negative inputs; maturity before issue; unknown fields in the input;
crossed, duplicate, stale and outlier quotes; holidays on coupon and maturity dates.

## 7. Delivery

* `make run` builds the Docker image and runs the full pipeline on the sample data in
  well under three minutes.
* Dependencies pinned with hashes (`requirements.lock`) and the base image pinned by
  digest.
* CI on GitHub Actions: lint, type check, tests with coverage, Docker build and the
  one-command run under a time limit.
