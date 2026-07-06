"""Query the project's Gemini API tier and per-model quota limits.

Uses the Cloud Quotas API against ``generativelanguage.googleapis.com`` (the
project-based Gemini Developer API, where tiers live). That service exposes
tier-named quota metrics such as ``generate_content_free_tier_requests``; reading
which tier's metrics carry limits lets us both report the limits and *infer* the
project's active tier.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from . import reference

GEMINI_SERVICE = "generativelanguage.googleapis.com"

# Metric-kind classification.
KIND_RPM = "rpm"  # requests / minute
KIND_RPD = "rpd"  # requests / day
KIND_TPM = "tpm"  # tokens / minute
KIND_OTHER = "other"


@dataclass
class QuotaEntry:
    quota_id: str
    metric: str
    display_name: str
    unit: str
    tier: str
    kind: str
    model: str | None
    value: int | None
    dimensions: dict[str, str] = field(default_factory=dict)


@dataclass
class TierReport:
    project: str
    service: str
    entries: list[QuotaEntry]
    inferred_tier: str
    inferred_label: str
    note: str = (
        "Tier is inferred from which tier-named quota metrics carry positive limits; "
        "verify against the AI Studio console. Limits are best-effort."
    )


def _classify_kind(metric: str, quota_id: str, unit: str) -> str:
    hay = reference.normalize(f"{metric} {quota_id}")
    unit_l = unit.lower()
    is_tokens = "token" in hay
    per_min = "/min" in unit_l or "perminute" in hay or "permin" in hay
    per_day = "/day" in unit_l or "perday" in hay
    if is_tokens:
        return KIND_TPM if (per_min or not per_day) else KIND_OTHER
    if "request" in hay or "request" in unit_l or unit_l.startswith("1/"):
        if per_day:
            return KIND_RPD
        if per_min:
            return KIND_RPM
    return KIND_OTHER


def _model_from_dimensions(dimensions: dict[str, str]) -> str | None:
    for key in ("model", "base_model", "model_id"):
        if dimensions.get(key):
            return dimensions[key]
    return None


def _iter_dimension_infos(quota_info: Any) -> Iterable[tuple[dict[str, str], int | None]]:
    """Yield (dimensions, value) pairs from a QuotaInfo's dimensions_infos.

    Falls back to a single (empty-dimensions, None) pair when a quota has no
    dimension breakdown, so every quota still produces at least one entry.
    """
    infos = list(getattr(quota_info, "dimensions_infos", []) or [])
    if not infos:
        yield {}, None
        return
    for info in infos:
        dimensions = dict(getattr(info, "dimensions", {}) or {})
        details = getattr(info, "details", None)
        value = getattr(details, "value", None) if details is not None else None
        yield dimensions, value


def _model_matches(entry_model: str, wanted: str) -> bool:
    """Match at hyphen boundaries so ``gemini-3.1-pro-preview`` matches base
    ``gemini-3.1-pro`` but ``gemini-3`` does not match ``gemini-3.1-...``."""
    e, w = entry_model.lower(), wanted.lower()
    return e == w or w.startswith(e + "-") or e.startswith(w + "-")


def _filter_by_models(entries: list[QuotaEntry], models: list[str]) -> list[QuotaEntry]:
    """Keep only entries whose model matches one of the requested models."""
    wanted = [m for m in models if m]
    return [e for e in entries if e.model and any(_model_matches(e.model, w) for w in wanted)]


def build_tier_report(
    quota_infos: Iterable[Any],
    project: str,
    service: str = GEMINI_SERVICE,
    models: list[str] | None = None,
) -> TierReport:
    """Pure transform: QuotaInfo objects -> structured TierReport (unit-testable).

    Tier is always inferred from the *full* metric set (a project's tier is global);
    ``models`` only filters which entries are shown.
    """
    entries: list[QuotaEntry] = []
    for qi in quota_infos:
        quota_id = getattr(qi, "quota_id", "") or ""
        metric = getattr(qi, "metric", "") or ""
        display = getattr(qi, "quota_display_name", "") or getattr(qi, "metric_display_name", "")
        unit = getattr(qi, "metric_unit", "") or ""

        # We only care about generate-content request/token quotas.
        hay = reference.normalize(f"{metric} {quota_id} {display}")
        if "generatecontent" not in hay and "generate" not in hay and "token" not in hay:
            continue

        tier = reference.tier_from_identifier(metric, quota_id, display)
        kind = _classify_kind(metric, quota_id, unit)

        for dimensions, value in _iter_dimension_infos(qi):
            entries.append(
                QuotaEntry(
                    quota_id=quota_id,
                    metric=metric,
                    display_name=display,
                    unit=unit,
                    tier=tier,
                    kind=kind,
                    model=_model_from_dimensions(dimensions),
                    value=value,
                    dimensions=dimensions,
                )
            )

    inferred = _infer_tier(entries)
    if models:
        entries = _filter_by_models(entries, models)
    return TierReport(
        project=project,
        service=service,
        entries=entries,
        inferred_tier=inferred,
        inferred_label=reference.tier_label(inferred),
    )


def max_limits_for_model(report: TierReport, model: str) -> dict[str, int | None]:
    """Highest defined RPM/TPM/RPD (across all tiers) for a model, for a combined view.

    Values use the Cloud Quotas convention where ``-1`` means unlimited (and beats any
    finite value). Returns ``None`` for a kind with no matching metric.
    """
    best: dict[str, int | None] = {KIND_RPM: None, KIND_TPM: None, KIND_RPD: None}
    for e in report.entries:
        if not e.model or e.kind not in best or e.value is None:
            continue
        if not _model_matches(e.model, model):
            continue
        cur = best[e.kind]
        if e.value < 0:  # unlimited wins
            best[e.kind] = -1
        elif cur is None or (cur >= 0 and e.value > cur):
            best[e.kind] = e.value
    return best


def _infer_tier(entries: list[QuotaEntry]) -> str:
    """Pick the highest-ranked tier that has at least one positive limit."""
    best = "unknown"
    best_rank = -2
    for entry in entries:
        if entry.tier == "unknown":
            continue
        if entry.value is None or entry.value <= 0:
            continue
        rank = reference.tier_rank(entry.tier)
        if rank > best_rank:
            best_rank = rank
            best = entry.tier
    return best


def _quotas_client(credentials: Any):
    from google.cloud import cloudquotas_v1

    return cloudquotas_v1.CloudQuotasClient(credentials=credentials)


def fetch_tier_report(
    credentials: Any,
    project: str,
    service: str = GEMINI_SERVICE,
    models: list[str] | None = None,
) -> TierReport:
    """Call the Cloud Quotas API and build a TierReport (optionally model-filtered)."""
    from google.cloud import cloudquotas_v1

    client = _quotas_client(credentials)
    parent = f"projects/{project}/locations/global/services/{service}"
    request = cloudquotas_v1.ListQuotaInfosRequest(parent=parent)
    quota_infos = list(client.list_quota_infos(request=request))
    return build_tier_report(quota_infos, project, service, models=models)
