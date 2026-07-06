"""``gemini-usage`` command-line interface.

Commands:
  tier    Show the project's Gemini API tier and per-model quota limits.
  probe   Ramp concurrency per (model, region) until the first 429.
  doctor  Auth + preflight only (go/no-go).
  run     tier + probe in one pass.
"""

from __future__ import annotations

import asyncio
from typing import Sequence

import typer
from google.api_core.exceptions import GoogleAPICallError

from . import auth, preflight, probe, render, tier
from .config import Config, resolve_config
from .render import console, err_console

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Diagnostics for a GCP project's Gemini API tier and serving concurrency.",
)

# Shared option definitions.
ProjectOpt = typer.Option(None, "--project", "-p", help="GCP project id (else env / ADC).")
KeyFileOpt = typer.Option(None, "--key-file", help="Service-account key file (tried before ADC).")
VmSaOpt = typer.Option(
    False, "--vm-sa", help="Use the VM's attached (GCE metadata) service account."
)
JsonOpt = typer.Option(False, "--json", help="Emit machine-readable JSON instead of tables.")
SkipPreflightOpt = typer.Option(False, "--skip-preflight", help="Skip API/permission checks.")


# --------------------------------------------------------------------------- #
# Shared setup
# --------------------------------------------------------------------------- #
def _authenticate(config: Config) -> auth.ResolvedCredentials:
    """Resolve credentials, offering a gcloud ADC login if none are found."""
    try:
        return auth.resolve_credentials(
            sa_key_file=config.sa_key_file,
            project=config.project,
            use_vm_sa=config.use_vm_sa,
        )
    except auth.CredentialsError as exc:
        err_console.print(f"[red]{exc}[/red]")
        if auth.gcloud_available() and typer.confirm(
            "Run 'gcloud auth application-default login' now?", default=True
        ):
            if auth.run_adc_login():
                # Retry via ADC after login.
                try:
                    return auth.resolve_credentials(
                        sa_key_file=None, project=config.project, use_vm_sa=config.use_vm_sa
                    )
                except auth.CredentialsError as exc2:
                    err_console.print(f"[red]{exc2}[/red]")
        raise typer.Exit(code=1) from exc


def _require_project(config: Config, resolved: auth.ResolvedCredentials) -> str:
    project = config.project or resolved.project
    if not project:
        err_console.print(
            "[red]No project resolved.[/red] Set --project, GEMINI_USAGE_PROJECT, "
            "or GOOGLE_CLOUD_PROJECT."
        )
        raise typer.Exit(code=1)
    return project


def _preflight(
    resolved: auth.ResolvedCredentials,
    project: str,
    *,
    required: Sequence[preflight.Capability],
    skip: bool,
    json_out: bool,
    allow_enable: bool = True,
    show_features: bool = False,
) -> preflight.PreflightResult | None:
    """Run preflight, optionally auto-enabling APIs.

    Gates only on the ``required`` capabilities: exits non-zero if one of them is
    unavailable, but reports the rest without blocking. When ``show_features`` is set,
    also renders the per-feature availability table. Returns the ``PreflightResult``
    (or ``None`` when skipped) so callers can decide which optional features to attempt.
    """
    if skip:
        return None

    with console.status("[bold]Running preflight checks...[/bold]"):
        result = preflight.run_checks(resolved.credentials, project)

    def _render(res: preflight.PreflightResult) -> None:
        if json_out:
            return
        if show_features:
            render.render_capabilities(preflight.evaluate_all(res))
        render.render_preflight_result(res)

    _render(result)

    # Offer to enable any disabled APIs.
    if result.disabled_apis:
        if (
            allow_enable
            and result.can_enable
            and not json_out
            and typer.confirm(
                f"Enable disabled APIs ({', '.join(result.disabled_apis)})?", default=True
            )
        ):
            try:
                with console.status("[bold]Enabling APIs...[/bold]"):
                    preflight.enable_apis(resolved.credentials, project, result.disabled_apis)
                console.print("[green]APIs enabled.[/green]")
                result = preflight.run_checks(resolved.credentials, project)
                _render(result)
            except Exception as exc:  # noqa: BLE001 - surface enable failures cleanly
                err_console.print(f"[red]Failed to enable APIs: {exc}[/red]")

    unmet = [c for c in required if not preflight.evaluate_capability(result, c).available]
    if unmet:
        err_console.print("\n[red]Preflight failed.[/red] The tool needs:")
        err_console.print(preflight.required_help(unmet))
        raise typer.Exit(code=1)
    return result


def _prepare(
    config: Config,
    *,
    required: Sequence[preflight.Capability],
    skip_preflight: bool,
    json_out: bool,
    show_features: bool = False,
) -> tuple[auth.ResolvedCredentials, str, preflight.PreflightResult | None]:
    resolved = _authenticate(config)
    project = _require_project(config, resolved)
    if not json_out:
        console.print(
            f"[dim]Auth: {resolved.source}"
            + (f" ({resolved.account})" if resolved.account else "")
            + f" | project: {project}[/dim]"
        )
    result = _preflight(
        resolved,
        project,
        required=required,
        skip=skip_preflight,
        json_out=json_out,
        show_features=show_features,
    )
    return resolved, project, result


def _fetch_tier(
    resolved: auth.ResolvedCredentials, project: str, models: list[str] | None = None
) -> tier.TierReport:
    """Query Cloud Quotas, turning API errors into a clean message + exit."""
    try:
        with console.status("[bold]Querying Cloud Quotas...[/bold]"):
            return tier.fetch_tier_report(resolved.credentials, project, models=models)
    except GoogleAPICallError as exc:
        err_console.print(f"[red]Could not query quotas:[/red] {getattr(exc, 'message', exc)}")
        err_console.print(
            "[dim]Ensure 'cloudquotas.googleapis.com' is enabled and the account has "
            "'cloudquotas.quotas.get' (grant roles/cloudquotas.viewer).[/dim]"
        )
        raise typer.Exit(code=1) from exc


def _try_fetch_tier(
    resolved: auth.ResolvedCredentials, project: str, models: list[str] | None = None
) -> tier.TierReport | None:
    """Best-effort tier query for ``run``: on API error, warn and return None."""
    try:
        with console.status("[bold]Querying Cloud Quotas...[/bold]"):
            return tier.fetch_tier_report(resolved.credentials, project, models=models)
    except GoogleAPICallError as exc:
        err_console.print(
            f"[yellow]Tier/limits unavailable:[/yellow] {getattr(exc, 'message', exc)} "
            "[dim](showing concurrency only)[/dim]"
        )
        return None


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
@app.command("tier")
def tier_cmd(
    project: str = ProjectOpt,
    key_file: str = KeyFileOpt,
    vm_sa: bool = VmSaOpt,
    json_out: bool = JsonOpt,
    skip_preflight: bool = SkipPreflightOpt,
    models: str = typer.Option(
        None, "--models", "-m", help="Only show these models (comma-separated)."
    ),
) -> None:
    """Show the project's Gemini API tier and per-model quota limits."""
    config = resolve_config(project=project, sa_key_file=key_file, use_vm_sa=vm_sa, models=models)
    resolved, proj, _ = _prepare(
        config,
        required=[preflight.TIER_CAPABILITY],
        skip_preflight=skip_preflight,
        json_out=json_out,
    )

    report = _fetch_tier(resolved, proj, models=config.models or None)

    if json_out:
        render.print_json(render.tier_report_to_dict(report))
    else:
        render.render_tier_report(report)


@app.command("probe")
def probe_cmd(
    project: str = ProjectOpt,
    key_file: str = KeyFileOpt,
    vm_sa: bool = VmSaOpt,
    json_out: bool = JsonOpt,
    skip_preflight: bool = SkipPreflightOpt,
    models: str = typer.Option(None, "--models", "-m", help="Comma-separated model ids."),
    regions: str = typer.Option(None, "--regions", "-r", help="Comma-separated regions."),
    max_concurrency: int = typer.Option(
        None,
        "--max-concurrency",
        "-c",
        show_default="64",
        help="Ramp ceiling — highest concurrency level to try (env GEMINI_USAGE_MAX_CONCURRENCY).",
    ),
    prompt: str = typer.Option(None, "--prompt", help="Probe prompt (keep it tiny)."),
    max_output_tokens: int = typer.Option(None, "--max-output-tokens", help="Output cap."),
    timeout: float = typer.Option(None, "--timeout", help="Per-request timeout (s)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the billable-calls confirmation."),
) -> None:
    """Ramp concurrency per (model, region) until the first 429."""
    config = resolve_config(
        project=project,
        sa_key_file=key_file,
        use_vm_sa=vm_sa,
        models=models,
        regions=regions,
        max_concurrency=max_concurrency,
        prompt=prompt,
        max_output_tokens=max_output_tokens,
        timeout=timeout,
    )
    if not config.models:
        err_console.print(
            "[red]No models specified.[/red] Pass --models or set GEMINI_USAGE_MODELS."
        )
        raise typer.Exit(code=1)

    resolved, proj, _ = _prepare(
        config,
        required=[preflight.PROBE_CAPABILITY],
        skip_preflight=skip_preflight,
        json_out=json_out,
    )
    _confirm_probe(config, yes=yes, json_out=json_out)
    cells = _run_probe(config, resolved, proj, json_out=json_out)

    if json_out:
        render.print_json(render.probe_results_to_dict(cells))
    else:
        render.render_probe_results(cells)


@app.command()
def doctor(
    project: str = ProjectOpt,
    key_file: str = KeyFileOpt,
    vm_sa: bool = VmSaOpt,
    json_out: bool = JsonOpt,
) -> None:
    """Auth + preflight, with a per-feature availability table (what will work)."""
    config = resolve_config(project=project, sa_key_file=key_file, use_vm_sa=vm_sa)
    # required=[] so no single feature hard-fails; the table reports each one.
    resolved, proj, result = _prepare(
        config, required=[], skip_preflight=False, json_out=json_out, show_features=True
    )
    statuses = preflight.evaluate_all(result)
    available = [s for s in statuses if s.available]

    if json_out:
        render.print_json(
            {
                "project": proj,
                "auth": {"source": resolved.source, "account": resolved.account},
                "features": render.capabilities_to_dict(statuses),
            }
        )
    if not available:
        err_console.print(
            "\n[red]Doctor: no features available.[/red] "
            "Fix the blockers above (enable APIs / grant permissions), then re-run."
        )
        raise typer.Exit(code=1)
    if not json_out:
        console.print(render.doctor_summary(statuses))


@app.command()
def run(
    project: str = ProjectOpt,
    key_file: str = KeyFileOpt,
    vm_sa: bool = VmSaOpt,
    json_out: bool = JsonOpt,
    skip_preflight: bool = SkipPreflightOpt,
    models: str = typer.Option(None, "--models", "-m", help="Comma-separated model ids."),
    regions: str = typer.Option(None, "--regions", "-r", help="Comma-separated regions."),
    max_concurrency: int = typer.Option(
        None,
        "--max-concurrency",
        "-c",
        show_default="64",
        help="Ramp ceiling — highest concurrency level to try (env GEMINI_USAGE_MAX_CONCURRENCY).",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the billable-calls confirmation."),
) -> None:
    """Run tier + probe in one pass with a consolidated report."""
    config = resolve_config(
        project=project,
        sa_key_file=key_file,
        use_vm_sa=vm_sa,
        models=models,
        regions=regions,
        max_concurrency=max_concurrency,
    )
    if not config.models:
        err_console.print(
            "[red]No models specified.[/red] Pass --models or set GEMINI_USAGE_MODELS."
        )
        raise typer.Exit(code=1)

    resolved, proj, pf = _prepare(
        config,
        required=[preflight.PROBE_CAPABILITY],
        skip_preflight=skip_preflight,
        json_out=json_out,
    )

    # Tier/limits is a bonus: attempt it only when the capability looks available
    # (or preflight was skipped), and never let its failure abort the probe.
    tier_available = (
        pf is None or preflight.evaluate_capability(pf, preflight.TIER_CAPABILITY).available
    )
    report: tier.TierReport | None = None
    if tier_available:
        report = _try_fetch_tier(resolved, proj, models=config.models or None)
    elif not json_out:
        console.print(
            "[dim]Skipping tier/limits (missing cloudquotas.quotas.get); "
            "showing concurrency only.[/dim]"
        )

    _confirm_probe(config, yes=yes, json_out=json_out)
    cells = _run_probe(config, resolved, proj, json_out=json_out)

    if json_out:
        render.print_json(
            {
                "tier": render.tier_report_to_dict(report) if report is not None else None,
                "probe": render.probe_results_to_dict(cells),
            }
        )
    else:
        render.render_probe_with_limits(cells, report)
        if report is not None:
            render.render_tier_report(report)


# --------------------------------------------------------------------------- #
# Probe helpers
# --------------------------------------------------------------------------- #
def _confirm_probe(config: Config, *, yes: bool, json_out: bool) -> None:
    if yes:
        return
    target = err_console if json_out else console
    target.print(
        f"[yellow]The probe makes real, billable Gemini calls[/yellow] "
        f"(models: {', '.join(config.models)}; regions: {', '.join(config.regions)}; "
        f"ramp to {config.max_concurrency})."
    )
    if not typer.confirm("Proceed?", default=True):
        raise typer.Exit(code=0)


def _run_probe(
    config: Config, resolved: auth.ResolvedCredentials, project: str, *, json_out: bool
) -> list[probe.CellResult]:
    total_cells = len(config.models) * len(config.regions)
    if json_out:
        return asyncio.run(probe.run_probe(config, resolved.credentials, project))

    with render.make_progress() as progress:
        reporter = render.ProbeProgress(progress, total_cells)
        return asyncio.run(
            probe.run_probe(
                config,
                resolved.credentials,
                project,
                on_cell_start=reporter.on_cell_start,
                on_level_done=reporter.on_level_done,
                on_cell_done=reporter.on_cell_done,
            )
        )


if __name__ == "__main__":
    app()
