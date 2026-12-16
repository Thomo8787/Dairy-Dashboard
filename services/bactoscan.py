"""BactoScan is exponential, so one high score throws an average off.

Any calculation uses a score above 50 as 50. The figure shown for that day
or that load stays the laboratory result, including values over 50.
"""

from __future__ import annotations

BACTOSCAN_CALC_CAP = 50


def cap_bactoscan(value: float) -> float:
    """Return ``value`` for a calculation, with scores above 50 counted as 50."""
    if value > BACTOSCAN_CALC_CAP:
        return float(BACTOSCAN_CALC_CAP)
    return value
