from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mealie.services.healthlabs import nutrition_curator_runner as runner
from mealie.services.healthlabs.nutrition_curator_worker import NutritionCuratorReport
from mealie.services.healthlabs.recipe_metadata_worker import RecipeMetadataReport
from mealie.services.openai.openai import OpenAIRequestRejected


class StopEvent:
    def __init__(self) -> None:
        self.stopped = False
        self.waits: list[int] = []

    def is_set(self) -> bool:
        return self.stopped

    def set(self, *_args) -> None:
        self.stopped = True

    def wait(self, seconds: int) -> bool:
        self.waits.append(seconds)
        self.stopped = True
        return True


def _settings():
    return SimpleNamespace(
        HEALTHLABS_NUTRITION_CURATOR_ENABLED=True,
        HEALTHLABS_NUTRITION_CURATOR_MATCHING_ENABLED=True,
        HEALTHLABS_NUTRITION_CURATOR_POLL_SECONDS=30,
        HEALTHLABS_NUTRITION_CURATOR_CONCURRENCY=2,
        HEALTHLABS_NUTRITION_CURATOR_MAX_CONCURRENCY=4,
    )


def test_main_waits_interruptibly_when_idle(monkeypatch) -> None:
    stop = StopEvent()
    handlers = []

    @contextmanager
    def session_context():
        yield object()

    class Worker:
        def __init__(self, session, *, should_stop):
            del session
            assert should_stop == stop.is_set

        def work_ids(self, **kwargs):
            return []

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Worker)
    monkeypatch.setattr(signal, "signal", lambda signum, handler: handlers.append((signum, handler)))

    assert runner.main() == 0
    assert stop.waits == [30]
    assert [signum for signum, _ in handlers][-2:] == [signal.SIGTERM, signal.SIGINT]


def test_signal_during_work_allows_current_decision_to_finish(monkeypatch, caplog) -> None:
    caplog.set_level("INFO")
    stop = StopEvent()
    calls = 0

    @contextmanager
    def session_context():
        yield object()

    class Worker:
        def __init__(self, session, *, should_stop, http_client=None, defer_unclaimable=False):
            del session, should_stop, http_client, defer_unclaimable

        def work_ids(self, **kwargs):
            return [uuid4()]

        async def run_work(self, _work_id):
            nonlocal calls
            calls += 1
            stop.set()
            return NutritionCuratorReport(1, 1, 0, 0, False)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Worker)
    monkeypatch.setattr(signal, "signal", lambda *_args: None)

    assert runner.main() == 0
    assert calls == 1
    assert stop.waits == []
    assert "approved=1" in caplog.text
    assert "provider-secret" not in caplog.text


def test_drain_uses_distinct_sessions_and_increases_concurrency(monkeypatch) -> None:
    stop = StopEvent()
    sessions: list[object] = []
    active = 0
    peak = 0
    shared_client = object()

    @contextmanager
    def session_context():
        session = object()
        sessions.append(session)
        yield session

    class Worker:
        def __init__(self, session, *, should_stop, http_client, defer_unclaimable):
            self.session = session
            assert should_stop == stop.is_set
            assert http_client is shared_client
            assert defer_unclaimable is True

        async def run_work(self, _work_id):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.001)
            active -= 1
            return NutritionCuratorReport(1, 1, 0, 0, False)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Worker)

    report, concurrency, frozen = asyncio.run(
        runner._drain(
            [uuid4() for _ in range(20)],
            initial_concurrency=2,
            max_concurrency=4,
            http_client=shared_client,
        )
    )

    assert (report.claimed, report.approved) == (20, 20)
    assert (concurrency, peak, frozen) == (4, 4, False)
    assert len(sessions) == len({id(session) for session in sessions}) == 20


def test_drain_holds_concurrency_after_first_throttle(monkeypatch) -> None:
    stop = StopEvent()
    throttled_id = uuid4()
    active = 0
    peak = 0

    @contextmanager
    def session_context():
        yield object()

    class Worker:
        def __init__(self, session, *, should_stop, defer_unclaimable):
            del session
            assert should_stop == stop.is_set
            assert defer_unclaimable is True

        async def run_work(self, work_id):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.001)
            active -= 1
            if work_id == throttled_id:
                return NutritionCuratorReport(1, 0, 0, 0, False, provider_error=True, throttled=True)
            return NutritionCuratorReport(1, 1, 0, 0, False)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Worker)

    report, concurrency, frozen = asyncio.run(
        runner._drain(
            [throttled_id, *(uuid4() for _ in range(19))],
            initial_concurrency=2,
            max_concurrency=8,
        )
    )

    assert report.throttled is True
    assert (concurrency, peak, frozen) == (2, 2, True)


def test_drain_returns_to_last_stable_concurrency_after_transport_saturation(monkeypatch) -> None:
    stop = StopEvent()
    calls = 0

    @contextmanager
    def session_context():
        yield object()

    class Worker:
        def __init__(self, session, *, should_stop, defer_unclaimable):
            del session
            assert should_stop == stop.is_set
            assert defer_unclaimable is True

        async def run_work(self, _work_id):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.001)
            if calls > 8:
                return NutritionCuratorReport(1, 0, 0, 0, False, provider_error=True, transport_error=True)
            return NutritionCuratorReport(1, 1, 0, 0, False)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Worker)

    report, concurrency, frozen = asyncio.run(
        runner._drain(
            [uuid4() for _ in range(40)],
            initial_concurrency=2,
            max_concurrency=8,
        )
    )

    assert report.transport_error is True
    assert (concurrency, frozen) == (2, True)


def test_metadata_consumer_advances_while_curator_request_is_waiting(monkeypatch):
    from mealie.services.healthlabs.recipe_metadata_worker import RecipeMetadataReport

    stop = StopEvent()
    metadata_done = asyncio.Event()
    curator_started = asyncio.Event()

    @contextmanager
    def session_context():
        yield object()

    class Curator:
        def __init__(self, session, **kwargs):
            pass

        def work_ids(self, **kwargs):
            return [uuid4()]

        async def run_work(self, work_id):
            curator_started.set()
            await asyncio.wait_for(metadata_done.wait(), timeout=1)
            stop.set()
            return NutritionCuratorReport(1, 1, 0, 0, False)

    class Metadata:
        def __init__(self, session, **kwargs):
            assert "provider_resolver" not in kwargs

        def work_ids(self, **kwargs):
            return [uuid4()]

        async def run_work(self, work_id):
            await asyncio.wait_for(curator_started.wait(), timeout=1)
            metadata_done.set()
            return RecipeMetadataReport(claimed=1, ready=1)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Curator)
    monkeypatch.setattr(runner, "RecipeMetadataWorker", Metadata, raising=False)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    monkeypatch.setattr(signal, "signal", lambda *_args: None)
    asyncio.run(runner._main())
    assert metadata_done.is_set()


def test_bounded_curator_windows_advance_past_terminal_prefix(monkeypatch):
    from uuid import UUID

    stop = StopEvent()
    ids = [UUID(int=i + 1) for i in range(131)]
    inspected = []
    cursors = []

    @contextmanager
    def session_context():
        yield object()

    class Curator:
        def __init__(self, session, **kwargs):
            pass

        def work_ids(self, *, limit, after):
            assert limit == 64
            cursors.append(after)
            return [i for i in ids if after is None or i > after][:limit]

        async def run_work(self, work_id):
            inspected.append(work_id)
            if work_id == ids[-1]:
                stop.set()
                return NutritionCuratorReport(1, 1, 0, 0, False)
            return NutritionCuratorReport(0, 0, 0, 0, False)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", Curator)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    asyncio.run(runner._curator_loop(object()))
    assert inspected == ids
    assert cursors == [None, ids[63], ids[127]]


def test_metadata_cancellation_closes_every_session_and_client(monkeypatch):
    import httpx2

    stop = StopEvent()
    started = asyncio.Event()
    closed = []
    sessions = []

    @contextmanager
    def session_context():
        session = object()
        sessions.append(session)
        try:
            yield session
        finally:
            closed.append(session)

    class Worker:
        def __init__(self, session, **kwargs):
            pass

        def work_ids(self, **kwargs):
            return [uuid4()]

        async def run_work(self, work_id):
            started.set()
            await asyncio.Event().wait()

    async def run():
        async with httpx2.AsyncClient() as client:
            task = asyncio.create_task(runner._metadata_loop(client))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with __import__("pytest").raises(asyncio.CancelledError):
                await task
        assert client.is_closed

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "RecipeMetadataWorker", Worker)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    asyncio.run(run())
    assert len(sessions) == 2 and closed == sessions


def test_nut_16_10_calories_are_computed_without_matching_foods(monkeypatch) -> None:
    stop = StopEvent()
    computed = []
    work_id = uuid4()

    @contextmanager
    def session_context():
        yield object()

    class MetadataWorker:
        def __init__(self, session, *, should_stop, http_client=None):
            del session, should_stop, http_client

        def work_ids(self, **kwargs):
            return [work_id]

        async def run_work(self, item):
            computed.append(item)
            stop.set()
            return RecipeMetadataReport(claimed=1, ready=1)

    def no_matching(*_args, **_kwargs):
        raise AssertionError("foods must not be matched")

    settings = _settings()
    settings.HEALTHLABS_NUTRITION_CURATOR_MATCHING_ENABLED = False
    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "get_app_settings", lambda: settings)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "RecipeMetadataWorker", MetadataWorker)
    monkeypatch.setattr(runner, "NutritionCuratorWorker", no_matching)
    monkeypatch.setattr(signal, "signal", lambda *_args: None)

    assert runner.main() == 0
    assert computed == [work_id]


def test_nut_16_11_new_foods_are_marked_and_a_failing_one_is_given_up(monkeypatch) -> None:
    stop = StopEvent()
    good, bad = uuid4(), uuid4()
    asked = []
    marked = set()

    @contextmanager
    def session_context():
        yield object()

    class DietaryWorker:
        def __init__(self, session, *, should_stop, http_client=None):
            del session, should_stop, http_client

        def food_ids(self, *, skip):
            left = [item for item in (good, bad) if item not in marked | skip]
            if not left:
                stop.set()
            return left

        async def mark(self, food_id):
            asked.append(food_id)
            if food_id == bad:
                raise RuntimeError("provider is down")
            marked.add(food_id)
            return True

    async def no_pause(_seconds):
        await asyncio.sleep(0)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "FoodDietaryWorker", DietaryWorker)
    monkeypatch.setattr(runner, "_metadata_pause", no_pause)

    asyncio.run(runner._dietary_loop(object()))

    assert asked == [good] + [bad] * runner.MAX_ATTEMPTS


def _run_dietary_loop(monkeypatch, pending: Callable, mark: Callable) -> None:
    """The loop with a worker that lists the foods with `pending` and marks one with `mark`."""

    @contextmanager
    def session_context():
        yield object()

    class DietaryWorker:
        def __init__(self, session, *, should_stop, http_client=None):
            del session, should_stop, http_client

        def food_ids(self, *, skip):
            return pending(skip)

        async def mark(self, food_id):
            return mark(food_id)

    async def no_pause(_seconds):
        await asyncio.sleep(0)

    monkeypatch.setattr(runner, "get_app_settings", _settings)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "FoodDietaryWorker", DietaryWorker)
    monkeypatch.setattr(runner, "_metadata_pause", no_pause)
    asyncio.run(asyncio.wait_for(runner._dietary_loop(object()), 5))


def test_nut_16_11_a_food_over_the_daily_limit_does_not_block_the_others(monkeypatch) -> None:
    stop = StopEvent()
    monkeypatch.setattr(runner, "STOP", stop)
    costly, cheap, later = uuid4(), uuid4(), uuid4()
    marked, asked = set(), []

    def pending(skip):
        # A page of two, like the real one of twenty: the costly food always comes first.
        return [item for item in (costly, cheap, later) if item not in marked | skip][:2]

    def mark(food_id):
        asked.append(food_id)
        if food_id == costly and asked.count(costly) <= runner.MAX_ATTEMPTS + 1:
            raise OpenAIRequestRejected
        marked.add(food_id)
        if len(marked) == 3:
            stop.set()
        return True

    _run_dietary_loop(monkeypatch, pending, mark)

    assert asked[:3] == [costly, cheap, later]  # the same pass goes on
    assert marked == {costly, cheap, later}  # and the refusals did not count as failures


def test_nut_16_11_a_food_renamed_often_is_marked_every_time(monkeypatch) -> None:
    stop = StopEvent()
    monkeypatch.setattr(runner, "STOP", stop)
    food, asked = uuid4(), []

    def pending(skip):
        if food in skip:
            stop.set()
        return [food] if food not in skip else []

    def mark(food_id):
        asked.append(food_id)
        if len(asked) == runner.MAX_ATTEMPTS + 2:
            stop.set()
        return True

    _run_dietary_loop(monkeypatch, pending, mark)

    assert len(asked) == runner.MAX_ATTEMPTS + 2


@pytest.mark.parametrize("asked_ai", [True, False])
def test_nut_16_9_the_curator_reads_each_unclear_line_once(monkeypatch, asked_ai: bool) -> None:
    stop = StopEvent()
    lines = [1, 2]
    asked = []

    @contextmanager
    def session_context():
        yield object()

    class LineWorker:
        def __init__(self, session, *, should_stop, http_client=None):
            del session, should_stop, http_client
            self.asked = False

        def line_ids(self, *, skip):
            left = [item for item in lines if item not in skip]
            if not left:
                stop.set()
            return left

        async def read(self, line_id):
            asked.append(line_id)
            self.asked = asked_ai
            return False  # the answer could not be used, or the provider was gone

    async def no_pause(_seconds):
        await asyncio.sleep(0)

    monkeypatch.setattr(runner, "STOP", stop)
    monkeypatch.setattr(runner, "get_app_settings", _settings)
    monkeypatch.setattr(runner, "session_context", session_context)
    monkeypatch.setattr(runner, "IngredientLineWorker", LineWorker)
    monkeypatch.setattr(runner, "_metadata_pause", no_pause)

    asyncio.run(runner._line_loop(object()))

    # a line that the AI has not seen gets another turn
    assert asked == (lines if asked_ai else lines * runner.MAX_ATTEMPTS)
