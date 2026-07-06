import json

import pytest
from google.auth.exceptions import DefaultCredentialsError, RefreshError

from gemini_usage import auth


class _FakeCreds:
    service_account_email = "sa@example.iam.gserviceaccount.com"

    def refresh(self, request):  # ADC validation calls this; no-op for tests
        pass


class _StaleCreds:
    def refresh(self, request):
        raise RefreshError("Reauthentication is needed")


def _vm_resolved():
    return auth.ResolvedCredentials(
        credentials=object(), project="vm-proj", source=auth.SOURCE_VM_SA, account="vm@sa"
    )


def test_service_account_used_first(tmp_path, monkeypatch):
    key = tmp_path / "key.json"
    key.write_text(json.dumps({"project_id": "sa-proj", "type": "service_account"}))

    monkeypatch.setattr(
        auth.service_account.Credentials,
        "from_service_account_file",
        classmethod(lambda cls, path, scopes: _FakeCreds()),
    )
    # ADC must NOT be consulted when a key file is provided.
    monkeypatch.setattr(
        "google.auth.default",
        lambda scopes=None: (_ for _ in ()).throw(AssertionError("ADC should not be called")),
    )

    resolved = auth.resolve_credentials(sa_key_file=str(key), project=None)
    assert resolved.source == auth.SOURCE_SERVICE_ACCOUNT
    assert resolved.project == "sa-proj"


def test_explicit_project_wins_over_key_file(tmp_path, monkeypatch):
    key = tmp_path / "key.json"
    key.write_text(json.dumps({"project_id": "sa-proj"}))
    monkeypatch.setattr(
        auth.service_account.Credentials,
        "from_service_account_file",
        classmethod(lambda cls, path, scopes: _FakeCreds()),
    )
    resolved = auth.resolve_credentials(sa_key_file=str(key), project="explicit")
    assert resolved.project == "explicit"


def test_missing_key_file_raises():
    with pytest.raises(auth.CredentialsError):
        auth.resolve_credentials(sa_key_file="/does/not/exist.json", project=None)


def test_falls_back_to_adc(monkeypatch):
    monkeypatch.setattr("google.auth.default", lambda scopes=None: (_FakeCreds(), "adc-proj"))
    resolved = auth.resolve_credentials(sa_key_file=None, project=None)
    assert resolved.source == auth.SOURCE_ADC
    assert resolved.project == "adc-proj"


def test_adc_failure_raises_when_no_vm_sa(monkeypatch):
    def _boom(scopes=None):
        raise DefaultCredentialsError("no creds")

    monkeypatch.setattr("google.auth.default", _boom)
    # Isolate from the real GCE metadata server (tests may run on a VM).
    monkeypatch.setattr(auth, "_try_vm_sa", lambda project: None)
    with pytest.raises(auth.CredentialsError):
        auth.resolve_credentials(sa_key_file=None, project=None)


def test_no_adc_falls_back_to_vm_sa(monkeypatch):
    def _boom(scopes=None):
        raise DefaultCredentialsError("no creds")

    monkeypatch.setattr("google.auth.default", _boom)
    monkeypatch.setattr(auth, "_try_vm_sa", lambda project: _vm_resolved())
    resolved = auth.resolve_credentials(sa_key_file=None, project=None)
    assert resolved.source == auth.SOURCE_VM_SA


def test_stale_adc_falls_back_to_vm_sa(monkeypatch):
    monkeypatch.setattr("google.auth.default", lambda scopes=None: (_StaleCreds(), "adc-proj"))
    monkeypatch.setattr(auth, "_try_vm_sa", lambda project: _vm_resolved())
    resolved = auth.resolve_credentials(sa_key_file=None, project=None)
    assert resolved.source == auth.SOURCE_VM_SA


def test_stale_adc_without_vm_sa_raises(monkeypatch):
    monkeypatch.setattr("google.auth.default", lambda scopes=None: (_StaleCreds(), "adc-proj"))
    monkeypatch.setattr(auth, "_try_vm_sa", lambda project: None)
    with pytest.raises(auth.CredentialsError):
        auth.resolve_credentials(sa_key_file=None, project=None)


def test_use_vm_sa_flag_forces_metadata(monkeypatch):
    monkeypatch.setattr(auth, "_from_vm_sa", lambda project: _vm_resolved())
    # Even with a key file present, the explicit flag takes precedence.
    resolved = auth.resolve_credentials(sa_key_file="/whatever.json", project=None, use_vm_sa=True)
    assert resolved.source == auth.SOURCE_VM_SA
