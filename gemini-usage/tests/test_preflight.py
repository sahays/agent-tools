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
