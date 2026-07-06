"""Credential resolution.

Order of preference (per the tool's design):

1. **Service account** key file, if one is configured.
2. **Application Default Credentials (ADC)**.
3. If neither is available, the caller is guided to run
   ``gcloud auth application-default login`` and we re-resolve.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

import google.auth
import google.auth.transport.requests
from google.auth import compute_engine
from google.auth.exceptions import DefaultCredentialsError, RefreshError
from google.oauth2 import service_account

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

# Credential source, for display/diagnostics.
SOURCE_SERVICE_ACCOUNT = "service_account"
SOURCE_ADC = "adc"
SOURCE_VM_SA = "vm_service_account"  # GCE metadata (attached) service account


class CredentialsError(RuntimeError):
    """Raised when no usable credentials could be resolved."""


@dataclass
class ResolvedCredentials:
    credentials: Any
    project: str | None
    source: str
    account: str | None = None


def resolve_credentials(
    *, sa_key_file: str | None, project: str | None, use_vm_sa: bool = False
) -> ResolvedCredentials:
    """Resolve credentials.

    Order: an explicit VM/attached service account (if ``use_vm_sa``) → a service
    account key file → Application Default Credentials. If ADC is present but
    expired/invalid (e.g. a stale ``gcloud auth application-default login``), we
    automatically fall back to the VM's attached service account when running on
    GCE. Raises :class:`CredentialsError` if nothing usable is found. The explicit
    ``project`` (from flag/env) always wins over any project from the credentials.
    """
    if use_vm_sa:
        return _from_vm_sa(project)
    if sa_key_file:
        return _from_service_account(sa_key_file, project)
    return _from_adc(project)


def _from_service_account(key_file: str, project: str | None) -> ResolvedCredentials:
    if not os.path.exists(key_file):
        raise CredentialsError(
            f"Service-account key file not found: {key_file}. "
            "Fix the path, unset GEMINI_USAGE_SA_KEY / GOOGLE_APPLICATION_CREDENTIALS "
            "to fall back to ADC, or run 'gcloud auth application-default login'."
        )
    try:
        creds = service_account.Credentials.from_service_account_file(key_file, scopes=SCOPES)
    except (ValueError, json.JSONDecodeError) as exc:
        raise CredentialsError(f"Invalid service-account key file {key_file}: {exc}") from exc

    sa_project = project or _project_from_key_file(key_file) or getattr(creds, "project_id", None)
    return ResolvedCredentials(
        credentials=creds,
        project=sa_project,
        source=SOURCE_SERVICE_ACCOUNT,
        account=getattr(creds, "service_account_email", None),
    )


def _from_adc(project: str | None) -> ResolvedCredentials:
    try:
        creds, adc_project = google.auth.default(scopes=SCOPES)
    except DefaultCredentialsError as exc:
        # No ADC at all — fall back to the VM's attached service account if present.
        vm = _try_vm_sa(project)
        if vm is not None:
            return vm
        raise CredentialsError(
            "No credentials found. Provide a service-account key "
            "(GEMINI_USAGE_SA_KEY / --key-file), use --vm-sa on a GCE VM, or run "
            "'gcloud auth application-default login' to set up ADC."
        ) from exc

    # Validate the ADC token. A stale gcloud login fails here ("Reauthentication
    # is needed"); on a VM we transparently switch to the attached service account.
    try:
        creds.refresh(_auth_request())
    except RefreshError as exc:
        vm = _try_vm_sa(project or adc_project)
        if vm is not None:
            return vm
        raise CredentialsError(
            "ADC credentials are expired or invalid and no VM service account is "
            "available. Run 'gcloud auth application-default login' to reauthenticate."
        ) from exc

    return ResolvedCredentials(
        credentials=creds,
        project=project or adc_project,
        source=SOURCE_ADC,
        account=_adc_account(creds),
    )


def _auth_request() -> google.auth.transport.requests.Request:
    return google.auth.transport.requests.Request()


def _metadata_project() -> str | None:
    try:
        from google.auth.compute_engine import _metadata

        return _metadata.get_project_id(_auth_request())
    except Exception:  # noqa: BLE001 - metadata may be unavailable off-GCE
        return None


def _from_vm_sa(project: str | None) -> ResolvedCredentials:
    """Use the VM's attached (GCE metadata) service account."""
    try:
        creds = compute_engine.Credentials()
        creds.refresh(_auth_request())  # validates and populates the SA email
    except Exception as exc:  # noqa: BLE001 - surface a clean message
        raise CredentialsError(
            "Could not use the VM's attached service account: "
            f"{exc}. Is this a GCE VM with a service account attached?"
        ) from exc
    return ResolvedCredentials(
        credentials=creds,
        project=project or _metadata_project() or getattr(creds, "project_id", None),
        source=SOURCE_VM_SA,
        account=getattr(creds, "service_account_email", None),
    )


def _try_vm_sa(project: str | None) -> ResolvedCredentials | None:
    try:
        return _from_vm_sa(project)
    except CredentialsError:
        return None


def _project_from_key_file(key_file: str) -> str | None:
    try:
        with open(key_file, encoding="utf-8") as fh:
            return json.load(fh).get("project_id")
    except (OSError, json.JSONDecodeError):
        return None


def _adc_account(creds: Any) -> str | None:
    return getattr(creds, "service_account_email", None) or getattr(creds, "signer_email", None)


def gcloud_available() -> bool:
    return shutil.which("gcloud") is not None


def run_adc_login() -> bool:
    """Run ``gcloud auth application-default login`` interactively.

    Returns True on success. The gcloud command handles its own browser/console
    flow; we simply inherit stdio so the user can complete it.
    """
    if not gcloud_available():
        return False
    result = subprocess.run(
        ["gcloud", "auth", "application-default", "login"],
        check=False,
    )
    return result.returncode == 0
