"""Configuration resolution.

Precedence for every value is: explicit CLI flag > environment variable > built-in
fallback. A local ``.env`` file (if present) is loaded into the environment first, so
env vars set there behave exactly like real environment variables.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

# Load .env once at import time. Real environment variables win over .env entries.
load_dotenv(override=False)

DEFAULT_REGIONS = ("global", "us-central1")
DEFAULT_PROMPT = "ping"
DEFAULT_MAX_OUTPUT_TOKENS = 4
DEFAULT_MAX_CONCURRENCY = 64
DEFAULT_TIMEOUT = 60.0


def _split(value: str | None) -> list[str]:
    """Parse a comma-separated env/flag value into a clean list."""
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _first(*values: str | None) -> str | None:
    """Return the first non-empty value (used to implement flag > env precedence)."""
    for value in values:
        if value:
            return value
    return None


def _truthy(value: str | None) -> bool:
    return bool(value) and value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    """Fully-resolved runtime configuration."""

    project: str | None
    sa_key_file: str | None
    use_vm_sa: bool = False
    models: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=lambda: list(DEFAULT_REGIONS))
    prompt: str = DEFAULT_PROMPT
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    timeout: float = DEFAULT_TIMEOUT


def resolve_config(
    *,
    project: str | None = None,
    sa_key_file: str | None = None,
    use_vm_sa: bool | None = None,
    models: str | None = None,
    regions: str | None = None,
    prompt: str | None = None,
    max_output_tokens: int | None = None,
    max_concurrency: int | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
) -> Config:
    """Merge CLI flags (arguments) with environment variables and fallbacks.

    ``env`` defaults to ``os.environ`` but is injectable for tests.
    """
    env = os.environ if env is None else env

    project = _first(project, env.get("GEMINI_USAGE_PROJECT"), env.get("GOOGLE_CLOUD_PROJECT"))
    sa_key_file = _first(
        sa_key_file, env.get("GEMINI_USAGE_SA_KEY"), env.get("GOOGLE_APPLICATION_CREDENTIALS")
    )
    resolved_use_vm_sa = (
        use_vm_sa if use_vm_sa is not None else _truthy(env.get("GEMINI_USAGE_USE_VM_SA"))
    )

    resolved_models = _split(models) or _split(env.get("GEMINI_USAGE_MODELS"))
    resolved_regions = (
        _split(regions) or _split(env.get("GEMINI_USAGE_REGIONS")) or list(DEFAULT_REGIONS)
    )

    resolved_prompt = _first(prompt, env.get("GEMINI_USAGE_PROMPT")) or DEFAULT_PROMPT

    resolved_max_tokens = _coerce_int(
        max_output_tokens, env.get("GEMINI_USAGE_MAX_OUTPUT_TOKENS"), DEFAULT_MAX_OUTPUT_TOKENS
    )
    resolved_max_conc = _coerce_int(
        max_concurrency, env.get("GEMINI_USAGE_MAX_CONCURRENCY"), DEFAULT_MAX_CONCURRENCY
    )
    resolved_timeout = _coerce_float(timeout, env.get("GEMINI_USAGE_TIMEOUT"), DEFAULT_TIMEOUT)

    return Config(
        project=project,
        sa_key_file=sa_key_file,
        use_vm_sa=resolved_use_vm_sa,
        models=resolved_models,
        regions=resolved_regions,
        prompt=resolved_prompt,
        max_output_tokens=resolved_max_tokens,
        max_concurrency=resolved_max_conc,
        timeout=resolved_timeout,
    )


def _coerce_int(flag: int | None, env_value: str | None, fallback: int) -> int:
    if flag is not None:
        return int(flag)
    if env_value:
        return int(env_value)
    return fallback


def _coerce_float(flag: float | None, env_value: str | None, fallback: float) -> float:
    if flag is not None:
        return float(flag)
    if env_value:
        return float(env_value)
    return fallback
