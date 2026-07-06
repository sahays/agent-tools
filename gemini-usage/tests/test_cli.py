"""End-to-end CLI tests: drive full command bodies with mocked cloud calls.

These exercise the wiring in cli.py (auth -> preflight -> tier/probe -> render)
without any network or credentials.
"""

from __future__ import annotations

import json

import pytest
from google.api_core.exceptions import PermissionDenied
from typer.testing import CliRunner

from gemini_usage import auth, cli, preflight, probe, tier
from gemini_usage.preflight import ApiState, PermissionState, PreflightResult
from gemini_usage.tier import QuotaEntry, TierReport

runner = CliRunner()


@pytest.fixture
def fake_creds(monkeypatch):
    resolved = auth.ResolvedCredentials(
        credentials=object(), project="test-proj", source="adc", account="me@example.com"
    )
    monkeypatch.setattr(cli.auth, "resolve_credentials", lambda **kw: resolved)
    return resolved


@pytest.fixture
def passing_preflight(monkeypatch):
    result = PreflightResult(
        apis=[ApiState(s, preflight.API_ENABLED) for s in preflight.REQUIRED_APIS],
        permissions=[PermissionState(p, True) for p in preflight.REQUIRED_PERMISSIONS],
    )
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: result)
    return result


def _fake_call_factory(credentials, project, config):
    async def call(model):
        return object()

    def factory(region):
        return call

    return factory


def _preflight_with(granted_perms):
    """Preflight result: all APIs enabled, only ``granted_perms`` granted."""
    all_perms = preflight.REQUIRED_PERMISSIONS + (preflight.ENABLE_PERMISSION,)
    return PreflightResult(
        apis=[ApiState(s, preflight.API_ENABLED) for s in preflight.REQUIRED_APIS],
        permissions=[PermissionState(p, p in granted_perms) for p in all_perms],
    )


def test_doctor_ok(fake_creds, passing_preflight):
    result = runner.invoke(cli.app, ["doctor", "--project", "p"])
    assert result.exit_code == 0, result.output
    assert "Doctor: ready" in result.output
    assert "Feature availability" in result.output  # the per-feature table title


def test_doctor_degraded_probe_only(fake_creds, monkeypatch):
    # Vertex granted, Cloud Quotas permission missing.
    result_obj = _preflight_with({"aiplatform.endpoints.predict"})
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: result_obj)
    result = runner.invoke(cli.app, ["doctor", "--project", "p"])
    assert result.exit_code == 0, result.output  # still go: probe works
    assert "Doctor: partial" in result.output


def test_doctor_json_reports_per_feature(fake_creds, monkeypatch):
    result_obj = _preflight_with({"aiplatform.endpoints.predict"})
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: result_obj)
    result = runner.invoke(cli.app, ["doctor", "--project", "p", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    features = {f["key"]: f for f in data["features"]}
    assert features["probe"]["available"] is True
    assert features["tier"]["available"] is False
    assert "cloudquotas.quotas.get" in features["tier"]["missing_permissions"]


def test_doctor_no_features_exits_nonzero(fake_creds, monkeypatch):
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: _preflight_with(set()))
    result = runner.invoke(cli.app, ["doctor", "--project", "p"])
    assert result.exit_code == 1
    assert "no features available" in result.output


def test_tier_renders(fake_creds, passing_preflight, monkeypatch):
    report = TierReport(
        project="test-proj",
        service=tier.GEMINI_SERVICE,
        entries=[
            QuotaEntry(
                "q",
                "generate_content_free_tier_requests",
                "Free RPM",
                "1/min",
                "free",
                tier.KIND_RPM,
                "gemini-2.5-flash",
                10,
                {},
            )
        ],
        inferred_tier="free",
        inferred_label="Free",
    )
    monkeypatch.setattr(cli.tier, "fetch_tier_report", lambda creds, project, models=None: report)
    result = runner.invoke(cli.app, ["tier", "--project", "p"])
    assert result.exit_code == 0, result.output
    assert "Inferred tier" in result.output
    assert "Free" in result.output


def test_tier_permission_denied_is_clean(fake_creds, passing_preflight, monkeypatch):
    def _boom(creds, project, models=None):
        raise PermissionDenied("Permission 'cloudquotas.quotas.get' denied")

    monkeypatch.setattr(cli.tier, "fetch_tier_report", _boom)
    result = runner.invoke(cli.app, ["tier", "--project", "p"])
    assert result.exit_code == 1
    assert "Could not query quotas" in result.output
    assert "Traceback" not in result.output


def test_probe_full_flow(fake_creds, passing_preflight, monkeypatch):
    # Replace the genai-backed factory with a fake so no real calls happen.
    monkeypatch.setattr(probe, "_default_call_factory", _fake_call_factory)
    result = runner.invoke(
        cli.app,
        [
            "probe",
            "--project",
            "p",
            "--models",
            "gemini-2.5-flash",
            "--regions",
            "global",
            "--max-concurrency",
            "2",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Concurrency probe" in result.output
    assert "gemini-2.5-flash" in result.output


def test_run_combined_view_shows_limits(fake_creds, passing_preflight, monkeypatch):
    report = TierReport(
        project="test-proj",
        service=tier.GEMINI_SERVICE,
        entries=[
            QuotaEntry(
                "q",
                "generate_content_tier_1_requests",
                "RPM",
                "1/min",
                "tier_1",
                tier.KIND_RPM,
                "m",
                1234,
                {},
            )
        ],
        inferred_tier="tier_1",
        inferred_label="Tier 1",
    )
    monkeypatch.setattr(cli.tier, "fetch_tier_report", lambda creds, project, models=None: report)
    monkeypatch.setattr(probe, "_default_call_factory", _fake_call_factory)
    result = runner.invoke(
        cli.app,
        ["run", "--project", "p", "--models", "m", "--regions", "global", "-c", "1", "--yes"],
    )
    assert result.exit_code == 0, result.output
    assert "max defined quota" in result.output  # combined table title
    assert "1234" in result.output  # the model's RPM limit shown alongside concurrency


def test_probe_works_without_quota_perms(fake_creds, monkeypatch):
    # Missing cloudquotas.quotas.get, but Vertex is granted: probe must still run,
    # without needing --skip-preflight.
    result_obj = _preflight_with({"aiplatform.endpoints.predict"})
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: result_obj)
    monkeypatch.setattr(probe, "_default_call_factory", _fake_call_factory)
    result = runner.invoke(
        cli.app,
        ["probe", "-p", "p", "-m", "gemini-2.5-flash", "-r", "global", "-c", "2", "--yes"],
    )
    assert result.exit_code == 0, result.output
    assert "Concurrency probe" in result.output


def test_probe_blocked_without_vertex_perm(fake_creds, monkeypatch):
    # Missing aiplatform.endpoints.predict: the probe's own capability is unmet.
    result_obj = _preflight_with({"cloudquotas.quotas.get"})
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: result_obj)
    result = runner.invoke(
        cli.app, ["probe", "-p", "p", "-m", "m", "-r", "global", "-c", "1", "--yes"]
    )
    assert result.exit_code == 1
    assert "aiplatform.endpoints.predict" in result.output


def test_run_degrades_when_quota_perm_missing(fake_creds, monkeypatch):
    # Preflight shows tier capability unavailable -> run skips tier entirely and
    # shows concurrency with n/a limit columns, exit 0.
    result_obj = _preflight_with({"aiplatform.endpoints.predict"})
    monkeypatch.setattr(cli.preflight, "run_checks", lambda creds, project: result_obj)
    monkeypatch.setattr(probe, "_default_call_factory", _fake_call_factory)

    def _should_not_be_called(*a, **k):
        raise AssertionError("tier fetch must be skipped when capability is unavailable")

    monkeypatch.setattr(cli.tier, "fetch_tier_report", _should_not_be_called)
    result = runner.invoke(
        cli.app, ["run", "-p", "p", "-m", "m", "-r", "global", "-c", "1", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert "max defined quota" in result.output
    assert "n/a" in result.output
    assert "Skipping tier/limits" in result.output


def test_run_degrades_when_tier_fetch_errors(fake_creds, passing_preflight, monkeypatch):
    # Capability looks available but the live tier call 403s: run must not abort.
    def _boom(creds, project, models=None):
        raise PermissionDenied("Permission 'cloudquotas.quotas.get' denied")

    monkeypatch.setattr(cli.tier, "fetch_tier_report", _boom)
    monkeypatch.setattr(probe, "_default_call_factory", _fake_call_factory)
    result = runner.invoke(
        cli.app, ["run", "-p", "p", "-m", "m", "-r", "global", "-c", "1", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert "Tier/limits unavailable" in result.output
    assert "n/a" in result.output


def test_probe_requires_models(fake_creds):
    result = runner.invoke(cli.app, ["probe", "--project", "p", "--skip-preflight"])
    assert result.exit_code == 1
    assert "No models specified" in result.output


def test_probe_json_output(fake_creds, passing_preflight, monkeypatch):
    monkeypatch.setattr(probe, "_default_call_factory", _fake_call_factory)
    result = runner.invoke(
        cli.app,
        [
            "probe",
            "--project",
            "p",
            "--models",
            "m",
            "--regions",
            "global",
            "--max-concurrency",
            "1",
            "--yes",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert '"max_clean_concurrency"' in result.output
