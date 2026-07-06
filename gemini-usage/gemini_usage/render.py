"""Rendering: rich progress bars, final tables, and JSON serialization."""

from __future__ import annotations

import json
from typing import Any

from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from .preflight import API_ENABLED, CapabilityStatus, PreflightResult
from .probe import CellResult
from .reference import tier_label
from .tier import TierReport, max_limits_for_model

console = Console()
err_console = Console(stderr=True)


def make_progress() -> Progress:
    """A progress bar with spinner, description, bar, count and elapsed time."""
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
    )


class ProbeProgress:
    """Wires probe callbacks to a rich progress bar (keeps rich out of probe.py)."""

    def __init__(self, progress: Progress, total_cells: int):
        self._progress = progress
        self._task = progress.add_task("Probing models x regions", total=total_cells)
        self._current = ""

    def on_cell_start(self, model: str, region: str) -> None:
        self._current = f"{model} @ {region}"
        self._progress.update(self._task, description=f"Probing {self._current}")

    def on_level_done(self, model: str, region: str, level) -> None:  # noqa: ANN001
        marker = "429!" if level.throttled else f"ok x{level.successes}"
        self._progress.update(
            self._task,
            description=f"Probing {model} @ {region} (conc {level.concurrency}: {marker})",
        )

    def on_cell_done(self, cell: CellResult) -> None:
        self._progress.advance(self._task, 1)


# --------------------------------------------------------------------------- #
# Preflight
# --------------------------------------------------------------------------- #
def render_preflight_result(result: PreflightResult) -> None:
    table = Table(title="Preflight", show_header=True, header_style="bold")
    table.add_column("Check")
    table.add_column("Item")
    table.add_column("Status")
    for api in result.apis:
        style = "green" if api.state == API_ENABLED else "red"
        status = api.state + (f" ({api.detail})" if api.detail else "")
        table.add_row("API", api.service, f"[{style}]{status}[/{style}]")
    for perm in result.permissions:
        style = "green" if perm.granted else "yellow"
        table.add_row(
            "Permission",
            perm.permission,
            f"[{style}]{'granted' if perm.granted else 'missing'}[/{style}]",
        )
    console.print(table)


def render_capabilities(statuses: list[CapabilityStatus]) -> None:
    """A feature-availability table: what works, and what blocks the rest."""
    table = Table(title="Feature availability", show_header=True, header_style="bold")
    table.add_column("Feature")
    table.add_column("Used by")
    table.add_column("Status")
    table.add_column("Blockers")

    for st in statuses:
        if st.available:
            status = "[green]available[/green]"
            blockers = "[green]—[/green]"
        else:
            status = "[red]unavailable[/red]"
            blockers = "[yellow]" + "; ".join(st.blockers) + "[/yellow]"
        table.add_row(st.capability.label, st.capability.used_by, status, blockers)
    console.print(table)


def doctor_summary(statuses: list[CapabilityStatus]) -> str:
    """One-line takeaway for ``doctor``: what works and how ``run`` will behave."""
    by_key = {s.capability.key: s.available for s in statuses}
    tier_ok = by_key.get("tier", False)
    probe_ok = by_key.get("probe", False)
    if tier_ok and probe_ok:
        return "[green]Doctor: ready.[/green] All features available (tier, probe, run)."
    if probe_ok and not tier_ok:
        return (
            "[yellow]Doctor: partial.[/yellow] Concurrency probe available; tier/limits "
            "unavailable. `probe` works and `run` shows concurrency with limits omitted; "
            "`tier` won't work until the blockers above are fixed."
        )
    if tier_ok and not probe_ok:
        return (
            "[yellow]Doctor: partial.[/yellow] Tier/limits available; concurrency probe "
            "unavailable. `tier` works, but `probe`/`run` won't until the blockers above "
            "are fixed."
        )
    return "[red]Doctor: no features available.[/red]"


# --------------------------------------------------------------------------- #
# Tier
# --------------------------------------------------------------------------- #
def _limit(value: int | None) -> str:
    if value is None:
        return "—"
    if value < 0:
        return "∞"  # Cloud Quotas uses -1 for "unlimited"
    return str(value)


def _short_metric(metric: str) -> str:
    """Trim the noisy service prefix so the metric fits the table."""
    return metric.split("/", 1)[1] if "/" in metric else metric


def render_tier_report(report: TierReport) -> None:
    console.print(
        f"\n[bold]Project:[/bold] {report.project}   "
        f"[bold]Inferred tier:[/bold] [cyan]{report.inferred_label}[/cyan]  "
        f"[dim](inferred)[/dim]"
    )
    if not report.entries:
        console.print(
            "[yellow]No generate-content quota metrics returned. "
            "The Cloud Quotas API may not expose tier metrics for this project, "
            "or none are provisioned.[/yellow]"
        )
        console.print(f"[dim]{report.note}[/dim]")
        return

    table = Table(title="Gemini API tier limits", show_header=True, header_style="bold")
    table.add_column("Tier")
    table.add_column("Model", no_wrap=True)
    table.add_column("Kind")
    table.add_column("Limit", justify="right")
    table.add_column("Metric")

    for entry in sorted(report.entries, key=lambda e: (e.model or "", e.tier, e.kind)):
        table.add_row(
            tier_label(entry.tier),
            entry.model or "—",
            entry.kind.upper(),
            _limit(entry.value),
            _short_metric(entry.metric or entry.quota_id),
        )
    console.print(table)
    console.print(f"[dim]{report.note}[/dim]")


# --------------------------------------------------------------------------- #
# Probe
# --------------------------------------------------------------------------- #
def _ms(value: float | None) -> str:
    return "—" if value is None else f"{value * 1000:.0f}"


def render_probe_results(cells: list[CellResult]) -> None:
    table = Table(
        title="Concurrency probe (ramp to first 429)", show_header=True, header_style="bold"
    )
    table.add_column("Model")
    table.add_column("Region")
    table.add_column("Max clean\nconcurrency", justify="right")
    table.add_column("429 at", justify="right")
    table.add_column("Success/\nTotal", justify="right")
    table.add_column("p50 ms", justify="right")
    table.add_column("p95 ms", justify="right")
    table.add_column("Note")

    for cell in cells:
        if not cell.available:
            style = "red"
        elif cell.max_clean_concurrency == 0:
            style = "yellow"
        else:
            style = "green"
        table.add_row(
            cell.model,
            cell.region,
            f"[{style}]{cell.max_clean_concurrency}[/{style}]",
            "—" if cell.throttle_onset is None else str(cell.throttle_onset),
            f"{cell.total_success}/{cell.total_requests}",
            _ms(cell.p50),
            _ms(cell.p95),
            cell.note,
        )
    console.print(table)


def render_probe_with_limits(cells: list[CellResult], report: TierReport | None) -> None:
    """Combined view: probe concurrency alongside each model's quota limits.

    ``report`` is ``None`` when tier/limits couldn't be read (e.g. the caller lacks
    ``cloudquotas.quotas.get``); the RPM/TPM/RPD columns then show ``n/a``.
    """
    table = Table(
        title="Concurrency probe + max defined quota (across tiers)",
        show_header=True,
        header_style="bold",
    )
    table.add_column("Model", no_wrap=True)
    table.add_column("Region")
    table.add_column("Max clean\nconcurrency", justify="right")
    table.add_column("429 at", justify="right")
    table.add_column("Success/\nTotal", justify="right")
    table.add_column("p95 ms", justify="right")
    table.add_column("RPM", justify="right")
    table.add_column("TPM", justify="right")
    table.add_column("RPD", justify="right")

    na = "[dim]n/a[/dim]"
    for cell in cells:
        style = (
            "red"
            if not cell.available
            else ("yellow" if cell.max_clean_concurrency == 0 else "green")
        )
        limits = max_limits_for_model(report, cell.model) if report is not None else None
        table.add_row(
            cell.model,
            cell.region,
            f"[{style}]{cell.max_clean_concurrency}[/{style}]",
            "—" if cell.throttle_onset is None else str(cell.throttle_onset),
            f"{cell.total_success}/{cell.total_requests}",
            _ms(cell.p95),
            na if limits is None else _limit(limits["rpm"]),
            na if limits is None else _limit(limits["tpm"]),
            na if limits is None else _limit(limits["rpd"]),
        )
    console.print(table)
    if report is None:
        console.print(
            "[dim]RPM/TPM/RPD unavailable — tier/limits not read (missing "
            "cloudquotas.quotas.get). Concurrency is observed in-flight requests.[/dim]"
        )
    else:
        console.print(
            "[dim]RPM/TPM/RPD = highest quota defined across tiers for the model "
            "(∞ = unlimited). Concurrency is observed in-flight requests, a different axis "
            "from per-minute rate.[/dim]"
        )


# --------------------------------------------------------------------------- #
# JSON
# --------------------------------------------------------------------------- #
def capabilities_to_dict(statuses: list[CapabilityStatus]) -> list[dict[str, Any]]:
    return [
        {
            "key": s.capability.key,
            "label": s.capability.label,
            "used_by": s.capability.used_by,
            "available": s.available,
            "missing_apis": s.missing_apis,
            "missing_permissions": s.missing_permissions,
        }
        for s in statuses
    ]


def tier_report_to_dict(report: TierReport) -> dict[str, Any]:
    return {
        "project": report.project,
        "service": report.service,
        "inferred_tier": report.inferred_tier,
        "inferred_label": report.inferred_label,
        "note": report.note,
        "entries": [
            {
                "tier": e.tier,
                "model": e.model,
                "kind": e.kind,
                "limit": e.value,
                "unit": e.unit,
                "metric": e.metric,
                "quota_id": e.quota_id,
                "dimensions": e.dimensions,
            }
            for e in report.entries
        ],
    }


def probe_results_to_dict(cells: list[CellResult]) -> list[dict[str, Any]]:
    return [
        {
            "model": c.model,
            "region": c.region,
            "available": c.available,
            "max_clean_concurrency": c.max_clean_concurrency,
            "throttle_onset": c.throttle_onset,
            "total_requests": c.total_requests,
            "total_success": c.total_success,
            "p50_seconds": c.p50,
            "p95_seconds": c.p95,
            "note": c.note,
            "levels": [
                {
                    "concurrency": lr.concurrency,
                    "successes": lr.successes,
                    "throttled": lr.throttled,
                    "errors": lr.errors,
                    "timeouts": lr.timeouts,
                    "not_found": lr.not_found,
                }
                for lr in c.levels
            ],
        }
        for c in cells
    ]


def print_json(obj: Any) -> None:
    console.print_json(json.dumps(obj))
