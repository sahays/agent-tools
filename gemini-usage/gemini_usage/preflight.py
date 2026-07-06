"""Preflight checks: required APIs and IAM permissions.

Before we query quotas or probe models we verify the target project has the needed
APIs enabled and the caller holds the needed permissions. Missing APIs can be
auto-enabled (with the caller's consent); anything that can't be fixed is reported
as an actionable list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from google.api_core.exceptions import GoogleAPICallError, RetryError

# APIs the tool needs.
REQUIRED_APIS: tuple[str, ...] = (
    "cloudquotas.googleapis.com",  # tier / quota lookup
    "generativelanguage.googleapis.com",  # Gemini Developer API (tier lives here)
    "aiplatform.googleapis.com",  # Vertex AI (regional concurrency probe)
)

# Permissions the tool needs to actually do its work.
REQUIRED_PERMISSIONS: tuple[str, ...] = (
    "cloudquotas.quotas.get",
    "aiplatform.endpoints.predict",
)

# Extra permission needed only for the auto-enable path.
ENABLE_PERMISSION = "serviceusage.services.enable"

API_ENABLED = "enabled"
API_DISABLED = "disabled"
API_ERROR = "error"


@dataclass
class ApiState:
    service: str
    state: str  # one of API_ENABLED / API_DISABLED / API_ERROR
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.state == API_ENABLED


@dataclass
class PermissionState:
    permission: str
    granted: bool


@dataclass
class PreflightResult:
    apis: list[ApiState] = field(default_factory=list)
    permissions: list[PermissionState] = field(default_factory=list)

    @property
    def disabled_apis(self) -> list[str]:
        return [a.service for a in self.apis if a.state == API_DISABLED]

    @property
    def errored_apis(self) -> list[ApiState]:
        return [a for a in self.apis if a.state == API_ERROR]

    @property
    def missing_permissions(self) -> list[str]:
        return [p.permission for p in self.permissions if not p.granted]

    @property
    def can_enable(self) -> bool:
        """True if the caller holds the permission needed to enable APIs."""
        return any(p.permission == ENABLE_PERMISSION and p.granted for p in self.permissions)

    @property
    def ok(self) -> bool:
        apis_ok = all(a.ok for a in self.apis)
        perms_ok = all(p.granted for p in self.permissions if p.permission in REQUIRED_PERMISSIONS)
        return apis_ok and perms_ok


def _service_usage_client(credentials: Any):
    from google.cloud import service_usage_v1

    return service_usage_v1.ServiceUsageClient(credentials=credentials)


def _projects_client(credentials: Any):
    from google.cloud import resourcemanager_v3

    return resourcemanager_v3.ProjectsClient(credentials=credentials)


def get_api_state(client: Any, project: str, service: str) -> ApiState:
    """Look up whether a single service is enabled on the project."""
    from google.cloud import service_usage_v1

    name = f"projects/{project}/services/{service}"
    try:
        svc = client.get_service(request=service_usage_v1.GetServiceRequest(name=name))
    except (GoogleAPICallError, RetryError) as exc:
        return ApiState(service, API_ERROR, detail=str(exc))
    enabled = svc.state == service_usage_v1.State.ENABLED
    return ApiState(service, API_ENABLED if enabled else API_DISABLED)


def check_apis(
    credentials: Any, project: str, services: tuple[str, ...] = REQUIRED_APIS
) -> list[ApiState]:
    client = _service_usage_client(credentials)
    return [get_api_state(client, project, svc) for svc in services]


def check_permissions(
    credentials: Any,
    project: str,
    permissions: tuple[str, ...] = REQUIRED_PERMISSIONS + (ENABLE_PERMISSION,),
) -> list[PermissionState]:
    """Return grant status for each requested permission via testIamPermissions."""
    client = _projects_client(credentials)
    try:
        resp = client.test_iam_permissions(
            resource=f"projects/{project}", permissions=list(permissions)
        )
        granted = set(resp.permissions)
    except (GoogleAPICallError, RetryError):
        # If we can't even test permissions, treat all as not-granted so the caller
        # surfaces the full required list rather than silently proceeding.
        granted = set()
    return [PermissionState(perm, perm in granted) for perm in permissions]


def enable_apis(credentials: Any, project: str, service_ids: list[str]) -> None:
    """Enable the given services and block until the operation completes."""
    from google.cloud import service_usage_v1

    client = _service_usage_client(credentials)
    request = service_usage_v1.BatchEnableServicesRequest(
        parent=f"projects/{project}", service_ids=service_ids
    )
    operation = client.batch_enable_services(request=request)
    operation.result()  # raises on failure


def run_checks(credentials: Any, project: str) -> PreflightResult:
    """Run API + permission checks and return a combined result."""
    return PreflightResult(
        apis=check_apis(credentials, project),
        permissions=check_permissions(credentials, project),
    )


def required_help() -> str:
    """Human-readable list of everything the tool needs, for failure output."""
    apis = "\n".join(f"  - {s}" for s in REQUIRED_APIS)
    perms = "\n".join(f"  - {p}" for p in REQUIRED_PERMISSIONS)
    return (
        "Required APIs (enable with `gcloud services enable <api> --project <p>`):\n"
        f"{apis}\n"
        "Required IAM permissions (grant a role such as roles/cloudquotas.viewer and "
        "roles/aiplatform.user):\n"
        f"{perms}\n"
        f"  - {ENABLE_PERMISSION}  (only needed to auto-enable APIs)"
    )
