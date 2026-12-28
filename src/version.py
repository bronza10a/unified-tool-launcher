"""Application version and metadata constants."""

from __future__ import annotations

import re

APP_NAME = "UnifiedToolLauncher"
APP_DISPLAY_NAME = "Unified Tool Launcher"
APP_VERSION = "2.1.0"
APP_VERSION_TUPLE = (2, 1, 0, 0)


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
    """Parse a semantic-like version string (e.g. '2.1.0.3') into an integer tuple."""
    nums = [int(n) for n in re.findall(r"\d+", str(version_str or ""))]
    if not nums:
        return (0,)
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:4])
