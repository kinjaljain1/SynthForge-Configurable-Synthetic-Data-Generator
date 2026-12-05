"""The config's distributions: how values are spread inside a field's limits.

    uniform      every value in [min, max] equally likely (dates/timestamps: start, end, step_minutes)
    normal       bell curve around mean with stddev, kept inside [min, max]
    weighted     listed values with weights: {"US": 30, "GB": 20}; "" stands for an empty field
    sequential   start, start + step, ... in row order
    skewed       small values most likely: P(min + k) is proportional to decay^k, up to max

Each function returns a plain number or the chosen value; values.py turns it into the field's type.
"""
from __future__ import annotations

import random
from typing import Any


def weighted(rng: random.Random, weights: dict[str, Any]) -> str:
    values = list(weights)
    return rng.choices(values, weights=[float(weights[v]) for v in values], k=1)[0]


def normal(rng: random.Random, mean: float, stddev: float, low: float, high: float) -> float:
    for _ in range(100):                                 # redraw rather than pile values up on the limits
        value = rng.gauss(mean, stddev)
        if low <= value <= high:
            return value
    return min(max(mean, low), high)


def skewed(rng: random.Random, low: int, high: int, decay: float) -> int:
    weights = [decay ** k for k in range(high - low + 1)]
    return low + rng.choices(range(high - low + 1), weights=weights, k=1)[0]


def sequential(spec: dict[str, Any], index: int) -> Any:
    return spec.get("start", 1) + index * spec.get("step", 1)


def bounds(spec: dict[str, Any] | None, low: Any, high: Any) -> tuple[Any, Any]:
    """A distribution's own min/max (or start/end) narrow the field's limits."""
    if not spec:
        return low, high
    new_low = spec.get("min", spec.get("start"))
    new_high = spec.get("max", spec.get("end"))
    if new_low is not None and (low is None or new_low > low):
        low = new_low
    if new_high is not None and (high is None or new_high < high):
        high = new_high
    return low, high
