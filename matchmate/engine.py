"""Persistent polling and delayed delivery. No LLM is used for polling."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace

from .http import SourceError
from .models import Fixture, Incident, Pending, Snapshot, Watch
from .providers import Sources
from .storage import StateStore

logger = logging.getLogger(__name__)
Render = Callable[[Watch, list[Incident], list[str]], Awaitable[str]]
Send = Callable[[str, str], Awaitable[bool]]


class WatchEngine:
    def __init__(
        self,
        sources: Sources,
        store: StateStore,
        render: Render,
        send: Send,
        *,
        poll_seconds: int = 90,
        halftime_seconds: int = 780,
        kinds: set[str] | None = None,
        now: Callable[[], float] = time.time,
    ):
        self.sources, self.store = sources, store
        self.render, self.send, self.now = render, send, now
        self.poll_seconds = max(30, min(300, poll_seconds))
        self.halftime_seconds = max(60, min(900, halftime_seconds))
        self.kinds = kinds if kinds is not None else {"goal", "red_card", "penalty", "var"}
        self.watches = store.load()
        self._locks: dict[str, asyncio.Lock] = {}

    async def start(
        self, session: str, owner: str, fixture: Fixture, *, delay: int = 120, dqd_id: str = ""
    ) -> Watch:
        watch_id = hashlib.sha256(f"{session}|{fixture.source}|{fixture.id}".encode()).hexdigest()[
            :20
        ]
        if watch_id in self.watches:
            return self.watches[watch_id]
        if len([watch for watch in self.watches.values() if watch.session == session]) >= 3:
            raise ValueError("当前聊天最多同时跟踪 3 场比赛，请先停止一场")
        if len(self.watches) >= 30:
            raise ValueError("插件当前最多跟踪 30 个观赛订阅")
        snapshot = await self.sources.snapshot(fixture, dqd_id)
        if snapshot.state == "finished":
            raise ValueError("这场比赛已经结束，请选择未开赛或正在进行的比赛")
        now = self.now()
        watch = Watch(
            id=watch_id,
            session=session,
            owner=owner,
            fixture=snapshot.fixture if fixture.source == "dqd" else fixture,
            started_at=now,
            expires_at=max(now, fixture.kickoff) + 6 * 3600,
            delay=max(90, min(120, int(delay))),
            dqd_id=dqd_id,
            seen={event.key: event.fingerprint for event in snapshot.incidents},
            known=snapshot.incidents[-300:],
            last_minute=snapshot.minute,
            last_score=snapshot.score,
            last_source=snapshot.fixture.source,
            last_period=snapshot.period,
            last_success=now,
        )
        watch.next_poll = self._next_poll(snapshot, now)
        # Another start request may have completed while the network was in flight.
        if watch_id in self.watches:
            return self.watches[watch_id]
        if (
            len(self.watches) >= 30
            or sum(item.session == session for item in self.watches.values()) >= 3
        ):
            raise ValueError("观赛订阅数量已达到限制，请先停止一场")
        self.watches[watch_id] = watch
        self.store.save(self.watches)
        return watch

    def stop(
        self, session: str, owner: str, fixture_id: str = "all", *, admin: bool = False
    ) -> int:
        removed = 0
        for key, watch in list(self.watches.items()):
            if watch.session != session or (fixture_id != "all" and watch.fixture.id != fixture_id):
                continue
            if watch.owner != owner and not admin:
                continue
            watch.active = False
            del self.watches[key]
            removed += 1
        self.store.save(self.watches)
        return removed

    def _next_poll(self, snapshot: Snapshot, now: float) -> float:
        if snapshot.state == "halftime":
            return now + self.halftime_seconds
        if snapshot.state == "pre" and snapshot.fixture.kickoff - now > 900:
            return now + min(900, snapshot.fixture.kickoff - now - 600)
        return now + self.poll_seconds

    def _ingest(self, watch: Watch, snapshot: Snapshot, now: float) -> None:
        if (
            snapshot.fixture.source == "dqd"
            and snapshot.score != watch.last_score
            and watch.last_score
        ):
            old = [int(value) for value in watch.last_score.split("-") if value.isdigit()]
            new = [int(value) for value in snapshot.score.split("-") if value.isdigit()]
            if len(old) == len(new) == 2 and not any(
                item.score == snapshot.score for item in snapshot.incidents
            ):
                recent_goals = [
                    item
                    for item in snapshot.incidents
                    if item.kind == "goal"
                    and item.key not in watch.seen
                    and item.minute >= watch.last_minute - 1
                ]
                kind = "var" if sum(new) < sum(old) else "goal"
                if recent_goals and kind == "goal":
                    max(recent_goals, key=lambda item: item.minute).score = snapshot.score
                else:
                    snapshot.incidents.append(
                        Incident(
                            id=f"score:{snapshot.score}",
                            source="dqd",
                            kind=kind,
                            minute=snapshot.minute,
                            text=f"比分由 {watch.last_score} 更新为 {snapshot.score}；具体过程尚待确认。",
                            score=snapshot.score,
                        )
                    )
        for event in snapshot.incidents:
            previous = watch.seen.get(event.key)
            if previous == event.fingerprint:
                continue
            watch.seen[event.key] = event.fingerprint
            if event.withdrawn:
                watch.pending.pop(event.key, None)
                continue
            if previous is not None:
                if previous.split("|", 1)[0] == event.kind:
                    if event.key in watch.pending:
                        watch.pending[event.key].incident = event
                    continue
                watch.pending.pop(event.key, None)
                suffix = hashlib.sha256(event.fingerprint.encode()).hexdigest()[:10]
                event = replace(
                    event,
                    id=f"{event.id}:revision:{suffix}",
                    kind="var",
                    text=f"赛况更正：{event.text}",
                    occurred_at=now,
                )
            elif (
                event.source == "dqd"
                and event.id.startswith("red_count:")
                and int(event.id.rsplit(":", 1)[-1])
                <= sum(
                    known.kind == "red_card" and known.side == event.side for known in watch.known
                )
            ):
                continue
            elif any(event.same_moment(known) for known in watch.known):
                continue
            watch.known.append(event)
            if event.kind not in self.kinds:
                continue
            occurred = event.occurred_at
            if occurred is None:
                # A provider without wallclock only supports minute-level estimates.
                occurred = now - max(0, snapshot.minute - event.minute) * 60
            occurred = min(occurred, now)
            if occurred < watch.started_at - 30 or now - occurred > 600:
                continue
            if (
                event.occurred_at is None
                and snapshot.period <= watch.last_period
                and event.minute < watch.last_minute - 2
            ):
                continue
            watch.pending[event.key] = Pending(event, max(now, occurred + watch.delay))
        watch.known = watch.known[-300:]
        watch.last_success = now
        watch.last_minute = (
            snapshot.minute
            if snapshot.period > watch.last_period
            else max(watch.last_minute, snapshot.minute)
        )
        watch.last_period = max(watch.last_period, snapshot.period)
        watch.last_score, watch.last_source = snapshot.score, snapshot.fixture.source
        watch.failures = 0
        watch.last_error = ""
        watch.next_poll = self._next_poll(snapshot, now)
        if snapshot.state == "finished" and not watch.finished_at:
            watch.finished_at = now

    async def _process(self, watch: Watch) -> None:
        async with self._locks.setdefault(watch.id, asyncio.Lock()):
            if not watch.active or watch.id not in self.watches:
                return
            now = self.now()
            for key, pending in list(watch.pending.items()):
                if now - pending.due_at > 600:
                    watch.pending.pop(key, None)
            if now > watch.expires_at or (
                watch.finished_at and now - watch.finished_at > 300 and not watch.pending
            ):
                watch.active = False
                self.watches.pop(watch.id, None)
                self.store.save(self.watches)
                return
            due = [
                item for item in watch.pending.values() if max(item.due_at, item.retry_at) <= now
            ]
            if now < watch.next_poll and not due:
                return
            try:
                snapshot = await self.sources.snapshot(watch.fixture, watch.dqd_id)
                if snapshot.state == "pre" and watch.last_minute > 0:
                    raise SourceError("Upstream regressed to pre-match state")
                if snapshot.period <= watch.last_period and snapshot.minute + 2 < watch.last_minute:
                    raise SourceError("Upstream returned an older match clock")
            except (SourceError, ValueError, KeyError, TypeError) as exc:
                watch.failures += 1
                watch.last_error = f"读取数据失败：{type(exc).__name__}: {exc}"[:240]
                watch.next_poll = now + min(
                    300, self.poll_seconds * 2 ** min(watch.failures - 1, 3)
                )
                for item in due:
                    item.retry_at = watch.next_poll
                self.store.save(self.watches)
                logger.warning(
                    "MatchMate source unavailable; retry scheduled (failure %s)", watch.failures
                )
                return
            if not watch.active or watch.id not in self.watches:
                return
            self._ingest(watch, snapshot, now)
            due = [
                item for item in watch.pending.values() if max(item.due_at, item.retry_at) <= now
            ]
            # A goal may disappear from the full event list while VAR is checking it.
            current_keys = {event.key for event in snapshot.incidents}
            for item in list(due):
                # A scoreboard-derived incident is local: it is not expected to
                # appear in the next provider response while the score is stable.
                score_confirmed = False
                if item.incident.source == "dqd" and item.incident.score:
                    try:
                        expected = tuple(map(int, item.incident.score.split("-")))
                        actual = tuple(map(int, snapshot.score.split("-")))
                        score_confirmed = len(expected) == len(actual) == 2 and all(
                            a >= e for a, e in zip(actual, expected, strict=True)
                        )
                    except ValueError:
                        pass
                if (
                    item.incident.kind == "goal"
                    and item.incident.source == snapshot.fixture.source
                    and item.incident.key not in current_keys
                    and not score_confirmed
                ):
                    watch.pending.pop(item.incident.key, None)
                    due.remove(item)
            self.store.save(self.watches)
            if not due:
                return
            cached = next((item.rendered_text for item in due if item.rendered_text), "")
            batch = [item for item in due if item.rendered_text == cached] if cached else due
            try:
                if not cached:
                    events = [item.incident for item in batch]
                    evidence = await self.sources.evidence(snapshot, events, watch.dqd_id)
                    cached = await self.render(watch, events, evidence)
                    if not cached.strip():
                        raise ValueError("Renderer returned empty text")
                    for item in batch:
                        item.rendered_text = cached
                    self.store.save(self.watches)
                if not watch.active or watch.id not in self.watches:
                    return
                if not await self.send(watch.session, cached):
                    raise RuntimeError("Platform did not accept the message")
                for item in batch:
                    watch.pending.pop(item.incident.key, None)
                watch.last_delivery = self.now()
                watch.last_error = ""
                self.store.save(self.watches)
            except Exception as exc:
                logger.exception("MatchMate event delivery failed")
                watch.last_error = f"生成或发送失败：{type(exc).__name__}"
                for item in batch:
                    item.attempts += 1
                    if item.attempts >= 3:
                        watch.pending.pop(item.incident.key, None)
                    else:
                        item.retry_at = self.now() + 30 * 2 ** (item.attempts - 1)
                self.store.save(self.watches)

    async def tick(self) -> None:
        results = await asyncio.gather(
            *(self._process(watch) for watch in list(self.watches.values())), return_exceptions=True
        )
        for result in results:
            if isinstance(result, Exception):
                logger.error("MatchMate watch task failed: %s", type(result).__name__)

    async def run(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(5)
