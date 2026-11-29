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
        phase_reports: bool = True,
        report_followup_seconds: int = 300,
        now: Callable[[], float] = time.time,
    ):
        self.sources, self.store = sources, store
        self.render, self.send, self.now = render, send, now
        self.poll_seconds = max(30, min(300, poll_seconds))
        self.halftime_seconds = max(60, min(900, halftime_seconds))
        self.kinds = kinds if kinds is not None else {"goal", "red_card", "penalty", "var"}
        self.phase_reports = phase_reports
        self.report_followup_seconds = max(0, min(600, report_followup_seconds))
        self.watches = store.load()
        self._locks: dict[str, asyncio.Lock] = {}

    async def start(
        self,
        session: str,
        owner: str,
        fixture: Fixture,
        *,
        delay: int = 120,
        dqd_id: str = "",
        alternate: Fixture | None = None,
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
        snapshot = await self.sources.snapshot(
            fixture, dqd_id, **({"alternate": alternate} if alternate else {})
        )
        if snapshot.state == "finished":
            raise ValueError("这场比赛已经结束，请选择未开赛或正在进行的比赛")
        now = self.now()
        watch = Watch(
            id=watch_id,
            session=session,
            owner=owner,
            fixture=fixture,
            started_at=now,
            expires_at=max(now, fixture.kickoff) + 6 * 3600,
            delay=max(90, min(120, int(delay))),
            dqd_id=dqd_id,
            alternate=alternate,
            seen={event.key: event.fingerprint for event in snapshot.incidents},
            known=snapshot.incidents[-300:],
            last_minute=snapshot.minute,
            last_score=snapshot.score,
            last_source=snapshot.fixture.source,
            last_period=snapshot.period,
            last_success=now,
            halftime_at=now if snapshot.state == "halftime" else 0,
        )
        watch.next_poll = self._next_poll(snapshot, now, watch.halftime_at)
        # Another start request may have completed while the network was in flight.
        if watch_id in self.watches:
            return self.watches[watch_id]
        if (
            len(self.watches) >= 30
            or sum(item.session == session for item in self.watches.values()) >= 3
        ):
            raise ValueError("观赛订阅数量已达到限制，请先停止一场")
        self.watches[watch_id] = watch
        if self.phase_reports and snapshot.state == "halftime":
            self._ingest(watch, snapshot, now)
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

    def _next_poll(self, snapshot: Snapshot, now: float, halftime_at: float = 0) -> float:
        if snapshot.state == "halftime":
            return max(now + self.poll_seconds, (halftime_at or now) + self.halftime_seconds)
        if snapshot.state == "pre" and snapshot.fixture.kickoff - now > 900:
            return now + min(900, snapshot.fixture.kickoff - now - 600)
        return now + self.poll_seconds

    def _ingest(self, watch: Watch, snapshot: Snapshot, now: float) -> None:
        if (
            self.phase_reports
            and (
                watch.last_period == 1
                or (
                    watch.started_at < watch.fixture.kickoff + 2700
                    and "phase:halftime" not in watch.seen
                )
            )
            and snapshot.period == 2
            and snapshot.state == "live"
            and snapshot.minute <= 60
            and (snapshot.halftime_score or watch.halftime_at)
        ):
            # A reload or source delay can skip HT. Use the explicit half-time
            # score and facts already observed in period one, never later goals.
            halftime = Snapshot(
                watch.fixture,
                "halftime",
                watch.last_minute,
                [event for event in watch.known if watch.last_period == 1 or event.minute <= 45],
                score=snapshot.halftime_score or watch.last_score,
                period=1,
            )
            self._queue_report(watch, halftime, now, late=True)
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
            else:
                known = next((item for item in watch.known if event.same_moment(item)), None)
                if known:
                    pending = watch.pending.get(known.key)
                    if pending and event.id.startswith("gif:") and not pending.rendered_text:
                        pending.incident = replace(
                            event,
                            id=pending.incident.id,
                            source=pending.incident.source,
                            occurred_at=pending.incident.occurred_at,
                            score=pending.incident.score or event.score,
                        )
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
        if snapshot.state == "halftime" and not watch.halftime_at:
            watch.halftime_at = now
        watch.next_poll = self._next_poll(snapshot, now, watch.halftime_at)
        if snapshot.state == "finished" and not watch.finished_at:
            watch.finished_at = now
        if self.phase_reports and snapshot.state in {"halftime", "finished"}:
            self._queue_report(watch, snapshot, now)

    def _queue_report(
        self, watch: Watch, snapshot: Snapshot, now: float, *, late: bool = False
    ) -> None:
        phase = "halftime" if snapshot.state == "halftime" else "fulltime"
        marker = "phase:" + phase
        key = f"{watch.fixture.source}:{marker}"
        facts, picked = [], []
        for event in snapshot.incidents:
            if event.kind not in {"goal", "red_card", "penalty", "var"} or any(
                event.same_moment(other) for other in picked
            ):
                continue
            picked.append(event)
            facts.append(f"{event.minute}分钟：{event.text}")
        label = (
            ("上半场总结（已进入下半场）" if late else "中场休息")
            if phase == "halftime"
            else "比赛结束"
        )
        text = (
            f"{label}，{'半场' if phase == 'halftime' else '最终'}比分 {snapshot.score}。"
            + "；".join(facts[-12:])
        )
        incident = Incident(
            marker,
            watch.fixture.source,
            phase,
            snapshot.minute,
            text[:5000],
            occurred_at=now,
            score=snapshot.score,
        )
        if marker not in watch.seen:
            watch.seen[marker] = "queued"
            watch.pending[key] = Pending(incident, now + watch.delay)
        elif key in watch.pending and not watch.pending[key].rendered_text:
            watch.pending[key].incident = incident

    async def _process(self, watch: Watch) -> None:
        async with self._locks.setdefault(watch.id, asyncio.Lock()):
            if not watch.active or watch.id not in self.watches:
                return
            now = self.now()
            for key, pending in list(watch.pending.items()):
                if now - pending.due_at > 600 or (
                    pending.report_only
                    and (now >= pending.report_until or not self.report_followup_seconds)
                ):
                    if pending.report_only:
                        watch.last_report_status = "补查已结束，仍未匹配对应文字动态，未补写细节"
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
                snapshot = await self.sources.snapshot(
                    watch.fixture,
                    watch.dqd_id,
                    **({"alternate": watch.alternate} if watch.alternate else {}),
                )
                if snapshot.state == "pre" and watch.last_minute > 0:
                    raise SourceError("Upstream regressed to pre-match state")
                if snapshot.period <= watch.last_period and snapshot.minute + 2 < watch.last_minute:
                    raise SourceError("Upstream returned an older match clock")
                if snapshot.fixture.source != watch.fixture.source and watch.last_score:
                    try:
                        old_score = tuple(map(int, watch.last_score.split("-")))
                        new_score = tuple(map(int, snapshot.score.split("-")))
                        if len(old_score) == len(new_score) == 2 and any(
                            new < old for new, old in zip(new_score, old_score, strict=True)
                        ):
                            raise SourceError(
                                "Backup returned an older score; waiting for the primary source"
                            )
                    except ValueError:
                        pass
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
            for item in list(due):
                if (
                    item.incident.kind == "fulltime"
                    and not snapshot.article_id
                    and now - watch.finished_at < 300
                ):
                    item.retry_at = min(watch.finished_at + 300, now + 60)
                    due.remove(item)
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
            batch = (
                [item for item in due if item.rendered_text == cached]
                if cached
                else [item for item in due if item.report_only == due[0].report_only]
            )
            try:
                if not cached:
                    evidence = []
                    for item in list(batch):
                        details = await self.sources.evidence(
                            snapshot, [item.incident], watch.dqd_id
                        )
                        if item.report_only and not details:
                            watch.last_report_status = (
                                snapshot.report_error or "对应文字动态仍未匹配，后台补查中"
                            )
                            item.retry_at = now + 60
                            batch.remove(item)
                            continue
                        evidence.extend(details)
                        if item.incident.kind in self.kinds:
                            can_follow = self.report_followup_seconds and (
                                watch.fixture.source == "dqd" or watch.dqd_id
                            )
                            watch.last_report_status = (
                                "已取得对应事件文字动态"
                                if details
                                else snapshot.report_error
                                or (
                                    "已确认事件，尚未匹配对应文字动态，后台补查中"
                                    if can_follow
                                    else "已确认事件，本次未匹配对应文字动态"
                                )
                            )
                            if not details and can_follow:
                                item.report_until = now + self.report_followup_seconds
                    if not batch:
                        self.store.save(self.watches)
                        return
                    events = [
                        replace(
                            item.incident,
                            kind="report_update",
                            text=f"刚才{item.incident.minute}分钟事件的文字战报补充（同一事件）：{item.incident.text}",
                        )
                        if item.report_only
                        else item.incident
                        for item in batch
                    ]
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
                    if not item.report_only and item.report_until > self.now():
                        item.report_only = True
                        item.rendered_text = ""
                        item.retry_at = self.now() + 60
                        item.attempts = 0
                    else:
                        watch.pending.pop(item.incident.key, None)
                watch.last_delivery = self.now()
                watch.last_error = ""
                if (
                    watch.finished_at
                    and self.now() - watch.finished_at >= 300
                    and not watch.pending
                ):
                    watch.active = False
                    self.watches.pop(watch.id, None)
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
