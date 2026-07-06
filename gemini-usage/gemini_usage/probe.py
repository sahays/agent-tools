"""Concurrency probe: ramp to first 429.

For each (model, region) we escalate the number of simultaneous in-flight requests
(1, 2, 4, 8, ...) until a request comes back ``429 RESOURCE_EXHAUSTED``. The highest
level that returned zero throttling is the observed "max clean concurrency". Requests
use a tiny prompt and a tiny output cap to keep the probe cheap.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .config import Config

# Per-request outcome classes.
STATUS_OK = "ok"
STATUS_THROTTLED = "throttled"  # 429 RESOURCE_EXHAUSTED
STATUS_NOT_FOUND = "not_found"  # model unavailable in region
STATUS_SERVER_ERROR = "server_error"
STATUS_TIMEOUT = "timeout"
STATUS_ERROR = "error"


@dataclass
class RequestResult:
    status: str
    latency: float | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK


@dataclass
class LevelResult:
    concurrency: int
    successes: int = 0
    throttled: int = 0
    errors: int = 0
    timeouts: int = 0
    not_found: int = 0
    latencies: list[float] = field(default_factory=list)

    @classmethod
    def from_results(cls, concurrency: int, results: list[RequestResult]) -> "LevelResult":
        lr = cls(concurrency=concurrency)
        for r in results:
            if r.status == STATUS_OK:
                lr.successes += 1
                if r.latency is not None:
                    lr.latencies.append(r.latency)
            elif r.status == STATUS_THROTTLED:
                lr.throttled += 1
            elif r.status == STATUS_TIMEOUT:
                lr.timeouts += 1
            elif r.status == STATUS_NOT_FOUND:
                lr.not_found += 1
            else:
                lr.errors += 1
        return lr


@dataclass
class CellResult:
    model: str
    region: str
    available: bool = True
    max_clean_concurrency: int = 0
    throttle_onset: int | None = None
    levels: list[LevelResult] = field(default_factory=list)
    note: str = ""

    @property
    def total_requests(self) -> int:
        return sum(
            lr.successes + lr.throttled + lr.errors + lr.timeouts + lr.not_found
            for lr in self.levels
        )

    @property
    def total_success(self) -> int:
        return sum(lr.successes for lr in self.levels)

    @property
    def _all_latencies(self) -> list[float]:
        out: list[float] = []
        for lr in self.levels:
            out.extend(lr.latencies)
        return out

    @property
    def p50(self) -> float | None:
        return _percentile(self._all_latencies, 50)

    @property
    def p95(self) -> float | None:
        return _percentile(self._all_latencies, 95)


# Callback hooks so a UI layer can render progress without probe knowing about rich.
OnCellStart = Callable[[str, str], None]
OnLevelDone = Callable[[str, str, LevelResult], None]
OnCellDone = Callable[[CellResult], None]


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    # Nearest-rank percentile.
    rank = max(0, min(len(ordered) - 1, round((pct / 100) * (len(ordered) - 1))))
    return ordered[rank]


def ramp_levels(max_concurrency: int) -> list[int]:
    """Powers of two up to (and including) ``max_concurrency``."""
    if max_concurrency < 1:
        return [1]
    levels: list[int] = []
    level = 1
    while level < max_concurrency:
        levels.append(level)
        level *= 2
    levels.append(max_concurrency)
    return sorted(set(levels))


def classify_error(exc: BaseException) -> str:
    """Map an exception from the genai client to a probe status.

    Works with real ``google.genai.errors`` (which expose ``.code``/``.message``)
    and with duck-typed fakes used in tests.
    """
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return STATUS_TIMEOUT
    code = getattr(exc, "code", None)
    if code is None:
        code = getattr(exc, "status_code", None)
    message = str(getattr(exc, "message", "") or exc).lower()
    if code == 429 or "resource_exhausted" in message or "429" in message:
        return STATUS_THROTTLED
    if (
        code == 404
        or "not_found" in message
        or "not found" in message
        or "was not found" in message
    ):
        return STATUS_NOT_FOUND
    if isinstance(code, int) and 500 <= code < 600:
        return STATUS_SERVER_ERROR
    return STATUS_ERROR


# A "call" is an async function taking (model) and performing one generate_content.
GenerateCall = Callable[[str], Awaitable[Any]]


async def _one_request(call: GenerateCall, model: str, timeout: float) -> RequestResult:
    start = time.monotonic()
    try:
        await asyncio.wait_for(call(model), timeout=timeout)
        return RequestResult(status=STATUS_OK, latency=time.monotonic() - start)
    except Exception as exc:  # noqa: BLE001 - deliberately classify all failures
        return RequestResult(status=classify_error(exc), error=str(exc)[:200])


async def run_level(
    call: GenerateCall, model: str, concurrency: int, timeout: float
) -> LevelResult:
    tasks = [_one_request(call, model, timeout) for _ in range(concurrency)]
    results = await asyncio.gather(*tasks)
    return LevelResult.from_results(concurrency, results)


async def probe_cell(
    call: GenerateCall,
    model: str,
    region: str,
    *,
    max_concurrency: int,
    timeout: float,
    on_level_done: OnLevelDone | None = None,
) -> CellResult:
    """Ramp one (model, region) until first 429 (or a hard failure at level 1)."""
    cell = CellResult(model=model, region=region)
    for level in ramp_levels(max_concurrency):
        lr = await run_level(call, model, level, timeout)
        cell.levels.append(lr)
        if on_level_done is not None:
            on_level_done(model, region, lr)

        if lr.throttled > 0:
            cell.throttle_onset = level
            break

        # No successes at this level → model likely unavailable in this region, or a
        # hard auth/quota failure. Stop and report; keep any prior clean level.
        if lr.successes == 0:
            if lr.not_found:
                cell.available = False
                cell.note = "model not available in region"
            else:
                cell.note = "no successful requests (errors/timeouts)"
            break

        cell.max_clean_concurrency = level

    if cell.throttle_onset is None and not cell.note:
        cell.note = f"no 429 up to concurrency {max_concurrency}"
    return cell


def _default_call_factory(credentials: Any, project: str, config: Config):
    """Build a per-region GenerateCall backed by the google-genai Vertex client."""
    from google import genai
    from google.genai import types

    gen_config = types.GenerateContentConfig(
        max_output_tokens=config.max_output_tokens, temperature=0
    )

    def factory(region: str) -> GenerateCall:
        client = genai.Client(
            vertexai=True, project=project, location=region, credentials=credentials
        )

        async def call(model: str) -> Any:
            return await client.aio.models.generate_content(
                model=model, contents=config.prompt, config=gen_config
            )

        return call

    return factory


async def run_probe(
    config: Config,
    credentials: Any,
    project: str,
    *,
    call_factory: Callable[[str], GenerateCall] | None = None,
    on_cell_start: OnCellStart | None = None,
    on_level_done: OnLevelDone | None = None,
    on_cell_done: OnCellDone | None = None,
) -> list[CellResult]:
    """Probe every (model, region) combination sequentially.

    Cells run one at a time so a 429 reflects the model/region's real ceiling rather
    than contention from other cells sharing our own bandwidth.
    """
    if call_factory is None:
        call_factory = _default_call_factory(credentials, project, config)

    results: list[CellResult] = []
    for region in config.regions:
        call = call_factory(region)
        for model in config.models:
            if on_cell_start is not None:
                on_cell_start(model, region)
            cell = await probe_cell(
                call,
                model,
                region,
                max_concurrency=config.max_concurrency,
                timeout=config.timeout,
                on_level_done=on_level_done,
            )
            results.append(cell)
            if on_cell_done is not None:
                on_cell_done(cell)
    return results
