"""Shared test fixtures and lightweight fakes.

Everything here avoids real network / credentials so the suite is safe to run in CI.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def _make_quota_info(
    quota_id: str,
    metric: str,
    unit: str,
    *,
    display: str = "",
    dimension_values: list[tuple[dict[str, str], int | None]] | None = None,
) -> SimpleNamespace:
    """Build a duck-typed QuotaInfo for tier tests."""
    dimensions_infos = []
    for dims, value in dimension_values or []:
        details = SimpleNamespace(value=value) if value is not None else None
        dimensions_infos.append(SimpleNamespace(dimensions=dims, details=details))
    return SimpleNamespace(
        quota_id=quota_id,
        metric=metric,
        metric_unit=unit,
        quota_display_name=display,
        metric_display_name=display,
        dimensions_infos=dimensions_infos,
    )


@pytest.fixture
def make_quota_info():
    """Factory fixture returning the QuotaInfo builder."""
    return _make_quota_info
