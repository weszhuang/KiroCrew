"""A person's queued chat turn waits past the queue expiry while its chat is open.

Without this, a message queued behind long turns ended after five minutes with
"This message did not start: Crew capacity (queue expired)", a dead end the
person could only answer by sending again.
"""

from __future__ import annotations

import asyncio
import subprocess

import pytest

from kiro_crew.config.sections_shared_crew import (
    QUEUE_EXPIRY_SECONDS,
    effective_limits,
    shared_crew_config_from,
)
from kiro_crew.shared_crew import admission_entry as entry
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew.admission import Liveness, OperationState, ReasonCode
from kiro_crew.shared_crew.containment import ContainmentReport, SliceManager
from kiro_crew.shared_crew.contracts import EnforcementLevel
from kiro_crew.shared_crew.work_store import WorkStore
from kiro_crew.taskq import lanes
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

S = OperationState
BOUND = 30.0


class _Req(dict):
    headers: dict = {}


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(start=50_000.0)


@pytest.fixture
def service(tmp_path, clock, monkeypatch):
    store = WorkStore(TaskStore(tmp_path / "t.db", clock=clock.time).open(), clock=clock.time)
    limits = effective_limits(
        shared_crew_config_from({"admission_enabled": True, "principal_concurrency": 1}),
        auto_crew_concurrency=8,
    )
    report = ContainmentReport(
        platform="linux",
        available=True,
        reason="",
        cpu=True,
        memory=True,
        pids=True,
        level=EnforcementLevel.BEST_EFFORT,
        hard_ready=True,
        slices_enabled=True,
    )
    svc = ag.AdmissionService(
        store,
        limits=limits,
        clock=clock.time,
        containment_probe=lambda: report,
        slices=SliceManager(
            runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
            systemctl="/usr/bin/systemctl",
        ),
        liveness=lambda ref: Liveness.STOPPED,
    )

    async def _current():
        return svc

    monkeypatch.setattr(ag, "current_service", _current)
    monkeypatch.setattr(ag, "_SERVICE", svc)
    monkeypatch.setattr(lanes, "_LANE_RESOLVER", svc.budget_for_session)
    yield svc
    entry._PENDING_SLOTS.clear()


async def _queue_behind_a_long_turn(service, *, still_live, keep_waiting=True):
    first = await entry.admit_chat_turn(_Req(), session_key="s1", slot_key="a", message="one")
    second = await entry.admit_chat_turn(_Req(), session_key="s2", slot_key="b", message="two")
    assert first.admitted and second.queued
    release = asyncio.Event()
    ran: list[str] = []
    ended: list[bool] = []

    async def turn(name):
        ran.append(name)
        if name == "a":
            await release.wait()
        return name

    long = asyncio.ensure_future(
        entry.admitted_chat_turn("a", first, turn("a"), still_live=lambda: True, on_ended=list)
    )
    waiting = asyncio.ensure_future(
        entry.admitted_chat_turn(
            "b",
            second,
            turn("b"),
            still_live=still_live,
            on_ended=lambda: ended.append(True),
            keep_waiting=keep_waiting,
        )
    )
    await async_wait_until(lambda: entry.admission_pending("b"))
    return second, release, ran, ended, long, waiting


@pytest.mark.asyncio
async def test_a_queued_turn_in_an_open_chat_outlives_the_queue_expiry(service, clock):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(
        service, still_live=lambda: True
    )
    for _ in range(3):
        clock.advance(QUEUE_EXPIRY_SECONDS + 1)
        await service.tick()
    assert service.live_work(second.work.work_id).state is S.QUEUED
    assert ended == []
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert await asyncio.wait_for(waiting, BOUND) == "b"
    assert ran == ["a", "b"]


@pytest.mark.asyncio
async def test_capacity_freed_between_ticks_past_the_old_expiry_starts_the_turn(service, clock):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(
        service, still_live=lambda: True
    )
    # A tick shortly before the expiry renews it, so a release that lands after the
    # old expiry and before the next tick promotes the turn instead of expiring it.
    clock.advance(QUEUE_EXPIRY_SECONDS - 1)
    await service.tick()
    clock.advance(2)
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert await asyncio.wait_for(waiting, BOUND) == "b"
    assert ran == ["a", "b"] and ended == []


@pytest.mark.asyncio
async def test_a_channel_or_agent_turn_keeps_the_plain_expiry(service, clock):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(
        service, still_live=lambda: True, keep_waiting=False
    )
    clock.advance(QUEUE_EXPIRY_SECONDS + 1)
    await service.tick()
    assert await asyncio.wait_for(waiting, BOUND) is None
    rec = service.live_work(second.work.work_id) or await service.current_work(second.work.work_id)
    assert rec.reason is ReasonCode.QUEUE_EXPIRED
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"


@pytest.mark.parametrize(
    ("kwargs", "keeps"),
    [
        ({}, True),
        ({"_turn_actor": "user"}, True),
        ({"_directive_channel_origin": True}, False),
        ({"_agent_started": True}, False),
        ({"_turn_actor": "cron"}, False),
        ({"_synthetic_payload": True}, False),
    ],
)
def test_only_a_persons_dashboard_turn_keeps_waiting(kwargs, keeps):
    from kiro_crew.shared_crew import turn_gate

    assert turn_gate._person_dashboard_turn(kwargs) is keeps


@pytest.mark.asyncio
async def test_a_queued_turn_whose_chat_closed_still_expires(service, clock):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(
        service, still_live=lambda: False
    )
    clock.advance(QUEUE_EXPIRY_SECONDS + 1)
    await service.tick()
    assert await asyncio.wait_for(waiting, BOUND) is None
    rec = service.live_work(second.work.work_id) or await service.current_work(second.work.work_id)
    assert rec.reason is ReasonCode.QUEUE_EXPIRED and ended == [True]
    assert second.work.work_id not in service._kept_waiting
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert ran == ["a"]
