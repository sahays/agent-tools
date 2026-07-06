"""Preflight checks: required APIs and IAM permissions.

Before we query quotas or probe models we verify the target project has the needed
APIs enabled and the caller holds the needed permissions. Missing APIs can be
auto-enabled (with the caller's consent); anything that can't be fixed is reported
as an actionable list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from google.api_core.exceptions import GoogleAPICallError, RetryError


@dataclass(frozen=True)
class Capability:
    """A distinct thing the tool can do, plus the APIs/permissions it needs.

    Each command requires only the capabilities it uses, so a caller who has
    Vertex access but not Cloud Quotas can still run the concurrency probe.
    """

    key: str  # short id: "tier" / "probe"
    label: str  # human label for tables
    used_by: str  # which commands rely on it
    apis: tuple[str, ...]
    permissions: tuple[str, ...]


TIER_CAPABILITY = Capability(
    key="tier",
    label="Tier & limits",
    used_by="tier, run",
    apis=(
        "cloudquotas.googleapis.com",  # tier / quota lookup
        "generativelanguage.googleapis.com",  # Gemini Developer API (tier lives here)
    ),
    permissions=("cloudquotas.quotas.get",),
)
PROBE_CAPABILITY = Capability(
    key="probe",
    label="Concurrency probe",
    used_by="probe, run",
    apis=("aiplatform.googleapis.com",),  # Vertex AI (regional concurrency probe)
    permissions=("aiplatform.endpoints.predict",),
)
CAPABILITIES: tuple[Capability, ...] = (TIER_CAPABILITY, PROBE_CAPABILITY)


def _dedupe(items: Iterable[str]) -> tuple[str, ...]:
    """Order-preserving de-duplication (capabilities may overlap in future)."""
    seen: dict[str, None] = {}
    for item in items:
        seen.setdefault(item, None)
    return tuple(seen)


# The full sets the tool may need, derived from the capabilities above so the two
# never drift. Individual commands gate on a capability subset (see cli.py).
REQUIRED_APIS: tuple[str, ...] = _dedupe(api for cap in CAPABILITIES for api in cap.apis)
REQUIRED_PERMISSIONS: tuple[str, ...] = _dedupe(
    perm for cap in CAPABILITIES for perm in cap.permissions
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


@dataclass
class CapabilityStatus:
    """Whether a single capability can run, given a preflight result."""

    capability: Capability
    available: bool
    missing_apis: list[str] = field(default_factory=list)  # disabled/errored
    missing_permissions: list[str] = field(default_factory=list)  # not granted

    @property
    def blockers(self) -> list[str]:
        """Flat, human-readable reasons the capability is unavailable."""
        return [f"API disabled: {a}" for a in self.missing_apis] + [
            f"missing perm: {p}" for p in self.missing_permissions
        ]


def evaluate_capability(result: PreflightResult, cap: Capability) -> CapabilityStatus:
    """Check a capability's APIs/permissions against a (full) preflight result.

    APIs or permissions the capability needs that weren't probed are treated as
    missing, so an unchecked requirement never reads as satisfied.
    """
    api_state = {a.service: a.ok for a in result.apis}
    granted = {p.permission for p in result.permissions if p.granted}
    missing_apis = [svc for svc in cap.apis if not api_state.get(svc, False)]
    missing_perms = [perm for perm in cap.permissions if perm not in granted]
    return CapabilityStatus(
        capability=cap,
        available=not missing_apis and not missing_perms,
        missing_apis=missing_apis,
        missing_permissions=missing_perms,
    )


def evaluate_all(result: PreflightResult) -> list[CapabilityStatus]:
    """Evaluate every known capability against a preflight result."""
    return [evaluate_capability(result, cap) for cap in CAPABILITIES]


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


def required_help(capabilities: Iterable[Capability] = CAPABILITIES) -> str:
    """Human-readable list of what the given capabilities need, for failure output."""
    caps = tuple(capabilities) or CAPABILITIES
    apis = "\n".join(f"  - {s}" for s in _dedupe(a for cap in caps for a in cap.apis))
    perms = "\n".join(f"  - {p}" for p in _dedupe(p for cap in caps for p in cap.permissions))
    return (
        "Required APIs (enable with `gcloud services enable <api> --project <p>`):\n"
        f"{apis}\n"
        "Required IAM permissions (grant a role such as roles/cloudquotas.viewer and "
        "roles/aiplatform.user):\n"
        f"{perms}\n"
        f"  - {ENABLE_PERMISSION}  (only needed to auto-enable APIs)"
    )
