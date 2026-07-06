from types import SimpleNamespace

from google.api_core.exceptions import PermissionDenied

from gemini_usage import preflight
from gemini_usage.preflight import (
    API_DISABLED,
    API_ENABLED,
    ENABLE_PERMISSION,
    ApiState,
    PermissionState,
    PreflightResult,
)


def test_result_ok_when_all_enabled_and_granted():
    result = PreflightResult(
        apis=[ApiState(s, API_ENABLED) for s in preflight.REQUIRED_APIS],
        permissions=[PermissionState(p, True) for p in preflight.REQUIRED_PERMISSIONS],
    )
    assert result.ok
    assert result.disabled_apis == []
    assert result.missing_permissions == []


def test_disabled_api_makes_result_not_ok():
    apis = [ApiState(s, API_ENABLED) for s in preflight.REQUIRED_APIS]
    apis[0] = ApiState(apis[0].service, API_DISABLED)
    result = PreflightResult(
        apis=apis,
        permissions=[PermissionState(p, True) for p in preflight.REQUIRED_PERMISSIONS],
    )
    assert not result.ok
    assert result.disabled_apis == [preflight.REQUIRED_APIS[0]]


def test_can_enable_reflects_enable_permission():
    granted = PreflightResult(permissions=[PermissionState(ENABLE_PERMISSION, True)])
    denied = PreflightResult(permissions=[PermissionState(ENABLE_PERMISSION, False)])
    assert granted.can_enable
    assert not denied.can_enable


def test_check_permissions_maps_granted_subset(monkeypatch):
    fake_client = SimpleNamespace(
        test_iam_permissions=lambda resource, permissions: SimpleNamespace(
            permissions=["cloudquotas.quotas.get"]
        )
    )
    monkeypatch.setattr(preflight, "_projects_client", lambda creds: fake_client)
    states = preflight.check_permissions(
        object(), "proj", permissions=("cloudquotas.quotas.get", "aiplatform.endpoints.predict")
    )
    by_name = {s.permission: s.granted for s in states}
    assert by_name["cloudquotas.quotas.get"] is True
    assert by_name["aiplatform.endpoints.predict"] is False


def test_check_permissions_handles_api_error(monkeypatch):
    def _boom(resource, permissions):
        raise PermissionDenied("nope")

    fake_client = SimpleNamespace(test_iam_permissions=_boom)
    monkeypatch.setattr(preflight, "_projects_client", lambda creds: fake_client)
    states = preflight.check_permissions(object(), "proj", permissions=("cloudquotas.quotas.get",))
    assert states[0].granted is False


def test_required_help_lists_apis_and_permissions():
    text = preflight.required_help()
    for api in preflight.REQUIRED_APIS:
        assert api in text
    for perm in preflight.REQUIRED_PERMISSIONS:
        assert perm in text


def test_required_help_scoped_to_capability():
    text = preflight.required_help([preflight.PROBE_CAPABILITY])
    assert "aiplatform.endpoints.predict" in text
    assert "aiplatform.googleapis.com" in text
    # Tier-only requirements must not appear when scoped to the probe capability.
    assert "cloudquotas.quotas.get" not in text
    assert "cloudquotas.googleapis.com" not in text


def _full_result(granted_perms):
    """Preflight result with every API enabled and only ``granted_perms`` granted."""
    all_perms = preflight.REQUIRED_PERMISSIONS + (ENABLE_PERMISSION,)
    return PreflightResult(
        apis=[ApiState(s, API_ENABLED) for s in preflight.REQUIRED_APIS],
        permissions=[PermissionState(p, p in granted_perms) for p in all_perms],
    )


def test_derived_required_sets_cover_capabilities():
    for cap in preflight.CAPABILITIES:
        for api in cap.apis:
            assert api in preflight.REQUIRED_APIS
        for perm in cap.permissions:
            assert perm in preflight.REQUIRED_PERMISSIONS


def test_evaluate_capability_available_when_all_present():
    result = _full_result(set(preflight.REQUIRED_PERMISSIONS))
    for cap in preflight.CAPABILITIES:
        status = preflight.evaluate_capability(result, cap)
        assert status.available
        assert status.blockers == []


def test_evaluate_capability_flags_missing_permission():
    # Vertex granted, Cloud Quotas permission missing.
    result = _full_result({"aiplatform.endpoints.predict"})
    probe = preflight.evaluate_capability(result, preflight.PROBE_CAPABILITY)
    tier = preflight.evaluate_capability(result, preflight.TIER_CAPABILITY)
    assert probe.available
    assert not tier.available
    assert tier.missing_permissions == ["cloudquotas.quotas.get"]
    assert any("cloudquotas.quotas.get" in b for b in tier.blockers)


def test_evaluate_capability_flags_disabled_api():
    result = _full_result(set(preflight.REQUIRED_PERMISSIONS))
    # Disable the Vertex API only.
    result.apis = [
        ApiState(a.service, API_DISABLED if a.service == "aiplatform.googleapis.com" else a.state)
        for a in result.apis
    ]
    probe = preflight.evaluate_capability(result, preflight.PROBE_CAPABILITY)
    assert not probe.available
    assert probe.missing_apis == ["aiplatform.googleapis.com"]
    # Tier capability is unaffected by a disabled Vertex API.
    assert preflight.evaluate_capability(result, preflight.TIER_CAPABILITY).available


def test_evaluate_all_covers_every_capability():
    statuses = preflight.evaluate_all(_full_result(set(preflight.REQUIRED_PERMISSIONS)))
    assert {s.capability.key for s in statuses} == {c.key for c in preflight.CAPABILITIES}
