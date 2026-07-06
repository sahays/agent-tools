import asyncio

from gemini_usage.config import Config
from gemini_usage.probe import (
    STATUS_ERROR,
    STATUS_NOT_FOUND,
    STATUS_SERVER_ERROR,
    STATUS_THROTTLED,
    STATUS_TIMEOUT,
    classify_error,
    probe_cell,
    ramp_levels,
    run_probe,
)


class FakeApiError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message or str(code))
        self.code = code
        self.message = message


def test_ramp_levels():
    assert ramp_levels(64) == [1, 2, 4, 8, 16, 32, 64]
    assert ramp_levels(5) == [1, 2, 4, 5]
    assert ramp_levels(1) == [1]
    assert ramp_levels(0) == [1]


def test_classify_error():
    assert classify_error(FakeApiError(429)) == STATUS_THROTTLED
    assert classify_error(FakeApiError(0, "RESOURCE_EXHAUSTED")) == STATUS_THROTTLED
    assert classify_error(FakeApiError(404)) == STATUS_NOT_FOUND
    assert classify_error(FakeApiError(0, "model was not found")) == STATUS_NOT_FOUND
    assert classify_error(FakeApiError(503)) == STATUS_SERVER_ERROR
    assert classify_error(asyncio.TimeoutError()) == STATUS_TIMEOUT
    assert classify_error(ValueError("boom")) == STATUS_ERROR


class Throttler:
    """Fake call that returns 429 whenever in-flight requests exceed ``limit``."""

    def __init__(self, limit):
        self.limit = limit
        self.inflight = 0

    async def __call__(self, model):
        self.inflight += 1
        try:
            await asyncio.sleep(0)  # let all concurrent calls start before we check
            if self.inflight > self.limit:
                raise FakeApiError(429, "RESOURCE_EXHAUSTED")
            return object()
        finally:
            self.inflight -= 1


async def test_probe_cell_ramps_to_first_429():
    call = Throttler(limit=5)
    cell = await probe_cell(call, "m", "us-central1", max_concurrency=64, timeout=5)
    assert cell.max_clean_concurrency == 4  # levels 1,2,4 clean; 8 throttles
    assert cell.throttle_onset == 8
    assert cell.available


async def test_probe_cell_no_throttle():
    call = Throttler(limit=1000)
    cell = await probe_cell(call, "m", "global", max_concurrency=8, timeout=5)
    assert cell.throttle_onset is None
    assert cell.max_clean_concurrency == 8
    assert "no 429" in cell.note


async def test_probe_cell_model_not_available():
    async def call(model):
        raise FakeApiError(404, "model not found")

    cell = await probe_cell(call, "m", "us-central1", max_concurrency=8, timeout=5)
    assert not cell.available
    assert cell.max_clean_concurrency == 0
    assert "not available" in cell.note


async def test_run_probe_iterates_models_and_regions():
    cfg = Config(
        project="p",
        sa_key_file=None,
        models=["m1", "m2"],
        regions=["global", "us-central1"],
        max_concurrency=2,
        timeout=5,
    )
    started = []

    def factory(region):
        return Throttler(limit=1000)

    cells = await run_probe(
        cfg,
        credentials=None,
        project="p",
        call_factory=factory,
        on_cell_start=lambda m, r: started.append((m, r)),
    )
    assert len(cells) == 4
    assert len(started) == 4
    assert {(c.model, c.region) for c in cells} == {
        ("m1", "global"),
        ("m2", "global"),
        ("m1", "us-central1"),
        ("m2", "us-central1"),
    }
