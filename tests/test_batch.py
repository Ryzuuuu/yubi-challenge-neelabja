"""Vectorised engine: parity with the scalar reference path, determinism, edge cases."""

from __future__ import annotations

import numpy as np
import pytest

from bondengine.batch import compile_book, dirty_and_slope, price_batch, yield_batch
from bondengine.pricing import dirty_price, price_from_yield, yield_floor, yield_from_price
from bondengine.synthetic import random_contexts


@pytest.fixture(scope="module")
def universe() -> tuple[list, np.ndarray]:  # type: ignore[type-arg]
    pairs = list(random_contexts(seed=11, count=600))
    contexts = [c for c, _ in pairs]
    yields = np.array([max(y, yield_floor(c) + 0.02) for c, y in pairs])
    return contexts, yields


def test_batch_prices_match_scalar(universe: tuple[list, np.ndarray]) -> None:  # type: ignore[type-arg]
    contexts, yields = universe
    book = compile_book(contexts)
    batch = price_batch(book, yields)
    scalar = np.array([price_from_yield(c, float(y)).clean
                       for c, y in zip(contexts, yields, strict=True)])
    np.testing.assert_allclose(batch, scalar, rtol=1e-12, atol=1e-10)


def test_batch_slopes_match_finite_differences(universe: tuple[list, np.ndarray]) -> None:  # type: ignore[type-arg]
    contexts, yields = universe
    book = compile_book(contexts)
    _, slope = dirty_and_slope(book, yields)
    h = 1e-6
    fd = np.array([(dirty_price(c, y + h) - dirty_price(c, y - h)) / (2 * h)
                   for c, y in zip(contexts, yields.tolist(), strict=True)])
    np.testing.assert_allclose(slope, fd, rtol=1e-5, atol=1e-6)


def test_batch_yields_round_trip_and_match_scalar(universe: tuple[list, np.ndarray]) -> None:  # type: ignore[type-arg]
    contexts, yields = universe
    book = compile_book(contexts)
    clean = price_batch(book, yields)
    keep = clean > 1e-6
    result = yield_batch(book, clean)
    assert result.solved[keep].all()
    np.testing.assert_allclose(result.yields[keep], yields[keep], atol=1e-9)
    sample = np.flatnonzero(keep)[:100]
    scalar = np.array([yield_from_price(contexts[i], float(clean[i])) for i in sample])
    np.testing.assert_allclose(result.yields[sample], scalar, atol=1e-10)


def test_batch_is_deterministic(universe: tuple[list, np.ndarray]) -> None:  # type: ignore[type-arg]
    contexts, yields = universe
    a = price_batch(compile_book(contexts), yields)
    b = price_batch(compile_book(contexts), yields)
    assert a.tobytes() == b.tobytes()


def test_infeasible_prices_give_nan_not_garbage(universe: tuple[list, np.ndarray]) -> None:  # type: ignore[type-arg]
    contexts, _ = universe
    book = compile_book(contexts[:4])
    # NaN, a negative dirty price, a zero dirty price, and an infinite price
    acc = book.accrued
    out = yield_batch(book, np.array([np.nan, -5.0 - acc[1], -acc[2], np.inf]))
    assert not out.solved.any()
    assert np.isnan(out.yields).all()


def test_shape_checks(universe: tuple[list, np.ndarray]) -> None:  # type: ignore[type-arg]
    contexts, _ = universe
    book = compile_book(contexts[:3])
    with pytest.raises(ValueError):
        price_batch(book, np.zeros(2))
    with pytest.raises(ValueError):
        yield_batch(book, np.zeros(4))
