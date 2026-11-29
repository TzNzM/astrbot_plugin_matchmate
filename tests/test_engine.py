import copy

import pytest

from matchmate.engine import WatchEngine
from matchmate.models import Fixture, Incident, Snapshot
from matchmate.providers import Sources
from matchmate.storage import StateStore


class FakeSources:
    def __init__(self):
        self.fixture = Fixture("1001", "espn", "Home", "Away", 1000)
        self.current = Snapshot(self.fixture, "live", 10, score="0-0")
        self.calls = 0

    async def snapshot(self, fixture, dqd_id=""):
        self.calls += 1
        return copy.deepcopy(self.current)

    async def evidence(self, snapshot, events, dqd_id):
        return []


@pytest.fixture
def rig(tmp_path):
    clock = [2000.0]
    sources = FakeSources()
    rendered, sent = [], []

    async def render(watch, events, evidence):
        rendered.append(events)
        return "factual reply"

    async def send(session, text):
        sent.append((session, text))
        return True

    engine = WatchEngine(
        sources, StateStore(tmp_path / "state.json"), render, send, now=lambda: clock[0]
    )
    return engine, sources, clock, rendered, sent


def goal(occurred_at=2010, event_id="g1", source="espn", score="1-0"):
    return Incident(
        event_id, source, "goal", 11, "Home goal", side="home", occurred_at=occurred_at, score=score
    )


async def begin(rig):
    engine, sources, _, _, _ = rig
    return await engine.start("chat1", "user1", sources.fixture)


async def test_polling_never_renders_without_new_event(rig):
    engine, _, clock, rendered, sent = rig
    await begin(rig)
    clock[0] += 100
    await engine.tick()
    assert rendered == sent == []


async def test_delay_is_from_event_not_discovery(rig):
    engine, sources, clock, rendered, sent = rig
    watch = await begin(rig)
    sources.current.incidents = [goal(2010)]
    sources.current.minute = 12
    clock[0] = 2100
    await engine.tick()
    assert watch.pending["espn:g1"].due_at == 2130
    assert not rendered
    clock[0] = 2129
    await engine.tick()
    assert not sent
    clock[0] = 2130
    await engine.tick()
    assert len(sent) == 1


async def test_midmatch_baseline_does_not_replay(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.incidents = [goal(1800)]
    await begin(rig)
    clock[0] += 150
    await engine.tick()
    assert rendered == sent == []


async def test_repeat_polls_are_deduplicated(rig):
    engine, sources, clock, rendered, sent = rig
    await begin(rig)
    sources.current.incidents = [goal()]
    clock[0] = 2200
    await engine.tick()
    clock[0] = 2300
    await engine.tick()
    assert len(rendered) == len(sent) == 1


async def test_cancelled_goal_is_not_sent(rig):
    engine, sources, clock, rendered, sent = rig
    watch = await begin(rig)
    sources.current.incidents = [goal()]
    clock[0] = 2100
    await engine.tick()
    sources.current.incidents = []
    clock[0] = 2130
    await engine.tick()
    assert not watch.pending
    assert rendered == sent == []


async def test_halftime_sleeps_regular_polling(rig):
    engine, sources, clock, _, _ = rig
    engine.phase_reports = False
    sources.current.state = "halftime"
    await begin(rig)
    calls = sources.calls
    clock[0] += 600
    await engine.tick()
    assert sources.calls == calls
    clock[0] += 181
    await engine.tick()
    assert sources.calls == calls + 1


async def test_session_and_owner_isolation(rig):
    engine, sources, _, _, _ = rig
    await begin(rig)
    await engine.start("chat2", "user1", sources.fixture)
    assert engine.stop("chat1", "user2") == 0
    assert engine.stop("chat2", "user1") == 1
    assert len(engine.watches) == 1


async def test_pending_survives_restart(rig):
    engine, sources, clock, rendered, sent = rig
    await begin(rig)
    sources.current.incidents = [goal()]
    clock[0] = 2100
    await engine.tick()
    restarted = WatchEngine(sources, engine.store, engine.render, engine.send, now=lambda: clock[0])
    clock[0] = 2130
    await restarted.tick()
    assert len(rendered) == len(sent) == 1


async def test_delivery_retry_reuses_generated_text(rig):
    engine, sources, clock, rendered, sent = rig
    await begin(rig)
    sources.current.incidents = [goal()]
    attempts = []

    async def send(session, text):
        attempts.append(text)
        return len(attempts) > 1

    engine.send = send
    clock[0] = 2200
    await engine.tick()
    clock[0] += 30
    await engine.tick()
    assert len(attempts) == 2
    assert len(rendered) == 1


async def test_stop_during_generation_prevents_send(rig):
    engine, sources, clock, _, sent = rig
    await begin(rig)
    sources.current.incidents = [goal()]

    async def render(watch, events, evidence):
        engine.stop("chat1", "user1")
        return "should not be sent"

    engine.render = render
    clock[0] = 2200
    await engine.tick()
    assert not sent


async def test_cross_provider_goal_does_not_repeat(rig):
    engine, sources, clock, rendered, sent = rig
    watch = await begin(rig)
    sources.current.incidents = [goal()]
    clock[0] = 2200
    await engine.tick()
    sources.current.fixture = Fixture("8001", "dqd", "主队", "客队", 1000)
    sources.current.incidents = [goal(event_id="other", source="dqd")]
    sources.current.score = "1-0"
    watch.dqd_id = "8001"
    clock[0] += 100
    await engine.tick()
    assert len(rendered) == len(sent) == 1


async def test_finished_watch_drains_queue_then_expires(rig):
    engine, sources, clock, _, sent = rig
    await begin(rig)
    sources.current.state = "finished"
    sources.current.incidents = [goal(2090)]
    clock[0] = 2100
    await engine.tick()
    assert engine.watches
    clock[0] = 2210
    await engine.tick()
    assert len(sent) == 1
    clock[0] = 2501
    await engine.tick()
    assert not engine.watches


async def test_stale_response_does_not_roll_back_clock(rig):
    engine, sources, clock, rendered, sent = rig
    watch = await begin(rig)
    sources.current.minute = 2
    sources.current.incidents = [goal()]
    clock[0] += 100
    await engine.tick()
    assert watch.last_minute == 10
    assert watch.failures == 1
    assert rendered == sent == []


def test_corrupt_state_is_not_overwritten(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        StateStore(path).load()
    assert path.read_text() == "broken"


async def test_second_half_clock_can_follow_long_first_half_stoppage(rig):
    engine, sources, clock, _, _ = rig
    sources.current.minute = 54
    sources.current.period = 1
    watch = await begin(rig)
    sources.current.minute = 46
    sources.current.period = 2
    sources.current.incidents = [Incident("g2", "espn", "goal", 46, "Second-half goal")]
    clock[0] += 100
    await engine.tick()
    assert watch.last_minute == 46
    assert watch.failures == 0
    assert watch.pending


async def test_score_only_dqd_goal_survives_the_delivery_recheck(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = Fixture("8001", "dqd", "主队", "客队", 1000)
    watch = await engine.start("chat1", "user1", sources.current.fixture)
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2100
    await engine.tick()
    assert watch.pending and not sent
    clock[0] = 2280
    await engine.tick()  # The report deadline expired; score is still 1-0.
    assert len(sent) == 1
    assert rendered[0][0].kind == "goal"
    assert watch.last_delivery == 2280


async def test_reversed_score_only_goal_is_not_delivered(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = Fixture("8001", "dqd", "主队", "客队", 1000)
    await engine.start("chat1", "user1", sources.current.fixture)
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2100
    await engine.tick()
    sources.current.score = "0-0"
    clock[0] = 2220
    await engine.tick()
    assert not sent
    assert not rendered


async def test_current_dqd_pipeline_delivers_once_when_gif_arrives_after_timeline(tmp_path):
    from matchmate.providers import Sources

    class Client:
        minute, score, scored, gif = 1, "0-0", False, False

        async def get(self, url, **kwargs):
            if "/data/detail/" in url:
                home, away = self.score.split("-")
                return {
                    "matchSample": {
                        "match_id": "1001",
                        "team_A_name": "主队",
                        "team_B_name": "客队",
                        "fs_A": home,
                        "fs_B": away,
                        "start_play": "1970-01-01 00:16:40",
                        "minute": str(self.minute),
                        "status": "Playing",
                        "minute_period": "1H",
                    }
                }
            assert "/data/overview/" in url
            return {
                "events": {
                    "2": {
                        "minute": "2",
                        "teamAEvents": [
                            {"code": "G", "person": "球员甲", "person_id": "11", "score": "1-0"}
                        ],
                    }
                }
                if self.scored
                else {},
                "gifCollection": [
                    {
                        "id": 3001,
                        "match_id": 1001,
                        "time": "2",
                        "title": "球员甲推射破门，主队1-0领先",
                        "score": "1-0",
                    }
                ]
                if self.gif
                else [],
            }

    client, clock, generated, sent = Client(), [2000.0], [], []

    async def render(watch, events, evidence):
        generated.append((events, evidence))
        return "通知"

    async def send(session, text):
        sent.append(text)
        return True

    engine = WatchEngine(
        Sources(client), StateStore(tmp_path / "state.json"), render, send, now=lambda: clock[0]
    )
    await engine.start("chat1", "owner", Fixture("1001", "dqd", "主队", "客队", 1000))
    client.minute, client.score, client.scored = 3, "1-0", True
    clock[0] = 2100
    await engine.tick()
    assert not sent
    client.minute, client.gif = 4, True
    clock[0] = 2160
    await engine.tick()
    assert len(sent) == len(generated) == 1
    assert "3001.html" in generated[0][1][0]
    clock[0] += 90
    await engine.tick()
    assert len(sent) == 1


async def test_halftime_report_is_sent_once_and_does_not_extend_the_pause(rig):
    engine, sources, clock, rendered, sent = rig
    watch = await begin(rig)
    sources.current.state, sources.current.minute = "halftime", 45
    clock[0] = 2100
    await engine.tick()
    assert watch.next_poll == 2880 and not sent
    clock[0] = 2220
    await engine.tick()
    assert len(sent) == 1 and rendered[0][0].kind == "halftime"
    assert watch.next_poll == 2880
    clock[0] = 2880
    await engine.tick()
    assert len(sent) == 1


async def test_starting_at_halftime_queues_a_report_without_waiting_thirteen_minutes(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.state, sources.current.minute = "halftime", 45
    watch = await begin(rig)
    assert watch.pending
    clock[0] = 2120
    await engine.tick()
    assert len(sent) == 1 and rendered[0][0].kind == "halftime"


async def test_fulltime_report_waits_for_the_article_then_sends_once(rig):
    engine, sources, clock, rendered, sent = rig
    await begin(rig)
    sources.current.state, sources.current.minute = "finished", 90
    clock[0] = 2100
    await engine.tick()
    clock[0] = 2220
    await engine.tick()
    assert not rendered and not sent
    sources.current.article_id = "4001"
    clock[0] = 2280
    await engine.tick()
    assert len(sent) == 1 and rendered[0][0].kind == "fulltime"
    clock[0] = 2401
    await engine.tick()
    assert len(sent) == 1 and not engine.watches


async def test_fulltime_without_an_article_eventually_sends_facts_and_finishes(rig):
    engine, sources, clock, rendered, sent = rig
    await begin(rig)
    sources.current.state, sources.current.minute = "finished", 90
    clock[0] = 2100
    await engine.tick()
    clock[0] = 2400
    await engine.tick()
    assert len(sent) == 1 and rendered[0][0].kind == "fulltime"
    assert not engine.watches


async def test_phase_report_deduplication_survives_restart(rig):
    engine, sources, clock, _, sent = rig
    await begin(rig)
    sources.current.state, sources.current.minute = "halftime", 45
    clock[0] = 2100
    await engine.tick()
    clock[0] = 2220
    await engine.tick()
    restarted = WatchEngine(sources, engine.store, engine.render, engine.send, now=lambda: clock[0])
    clock[0] = 2880
    await restarted.tick()
    assert len(sent) == 1


async def test_skipping_ht_during_reload_uses_explicit_half_score_without_later_goals(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.period, sources.current.minute = 1, 45
    await begin(rig)
    sources.current.period, sources.current.minute = 2, 50
    sources.current.halftime_score, sources.current.score = "1-0", "2-0"
    sources.current.incidents = [
        Incident("later", "espn", "goal", 49, "下半场又进球", occurred_at=2050)
    ]
    clock[0] = 2100
    await engine.tick()
    phase = next(
        p.incident
        for w in engine.watches.values()
        for p in w.pending.values()
        if p.incident.kind == "halftime"
    )
    assert "1-0" in phase.text and "下半场又进球" not in phase.text
    assert "已进入下半场" in phase.text


async def test_alternate_fixture_metadata_survives_state_roundtrip(rig):
    engine, sources, _, _, _ = rig
    watch = await begin(rig)
    watch.alternate = Fixture("2001", "espn", "Home", "Away", 1000)
    engine.store.save(engine.watches)
    restored = engine.store.load()[watch.id]
    assert restored.alternate == watch.alternate


async def test_backup_cannot_roll_back_the_primary_score_even_with_a_newer_clock(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = Fixture("8001", "dqd", "主队", "客队", 1000)
    sources.current.score = "4-0"
    watch = await engine.start("chat1", "user1", sources.current.fixture)
    sources.current.fixture = Fixture("1001", "espn", "Home", "Away", 1000)
    sources.current.score, sources.current.minute = "2-0", 15
    clock[0] += 100
    await engine.tick()
    assert watch.last_score == "4-0" and watch.failures == 1
    assert not rendered and not sent


async def test_primary_can_confirm_a_var_score_reversal(rig):
    engine, sources, clock, _, _ = rig
    sources.current.fixture = Fixture("8001", "dqd", "主队", "客队", 1000)
    sources.current.score = "1-0"
    watch = await engine.start("chat1", "user1", sources.current.fixture)
    sources.current.score, sources.current.minute = "0-0", 12
    clock[0] += 100
    await engine.tick()
    assert watch.last_score == "0-0" and watch.failures == 0
    assert any(p.incident.kind == "var" for p in watch.pending.values())


async def test_missing_report_waits_thirty_seconds_then_sends_once_after_restart(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    sources.evidence = Sources(None).evidence
    watch = await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2130
    await engine.tick()
    assert not rendered and not sent
    pending = next(iter(watch.pending.values()))
    assert pending.retry_at == 2160 and pending.report_until == 2190
    calls = sources.calls
    clock[0] = 2159
    await engine.tick()
    assert sources.calls == calls
    restarted = WatchEngine(sources, engine.store, engine.render, engine.send, now=lambda: clock[0])
    sources.current.incidents.append(
        Incident("gif:3001", "dqd", "goal", 11, "横传后推射破门", score="1-0")
    )
    sources.current.report = [
        (11, "第11分钟，横传后推射破门，1-0（https://m.dongqiudi.com/article/3001.html）")
    ]
    clock[0] = 2160
    await restarted.tick()
    assert len(sent) == len(rendered) == 1 and rendered[0][0].kind == "goal"
    assert "横传" in rendered[0][0].text
    assert not restarted.watches[watch.id].pending
    clock[0] = 2400
    await restarted.tick()
    assert len(sent) == 1


async def test_missing_report_sends_only_once_at_three_minutes_from_the_event(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    watch = await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    for moment in (2130, 2160, 2189):
        clock[0] = moment
        await engine.tick()
        assert not rendered and not sent
    clock[0] = 2190  # Event at 2010 + 180 seconds, not discovery + 180.
    await engine.tick()
    assert len(rendered) == len(sent) == 1 and not watch.pending
    assert "最长等待" in watch.last_report_status
    clock[0] = 2400
    sources.current.incidents.append(
        Incident("gif:3001", "dqd", "goal", 11, "迟到的文字", score="1-0")
    )
    await engine.tick()
    assert len(sent) == 1


async def test_late_gif_enriches_pending_goal_without_postponing_its_due_time(rig):
    engine, sources, clock, _, _ = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    watch = await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2100
    await engine.tick()
    original_due = next(iter(watch.pending.values())).due_at
    snapshot = sources.current
    snapshot.incidents.append(
        Incident("gif:3001", "dqd", "goal", 11, "横传后推射破门", score="1-0")
    )
    engine._ingest(watch, snapshot, 2120)
    assert len(watch.pending) == 1
    pending = next(iter(watch.pending.values()))
    assert pending.due_at == original_due and "横传" in pending.incident.text


async def test_one_event_waiting_for_details_does_not_block_another_ready_event(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    sources.evidence = Sources(None).evidence
    await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2130
    await engine.tick()
    assert not sent
    sources.current.incidents.extend(
        [
            Incident("gif:3001", "dqd", "goal", 11, "第一次进球详情", score="1-0"),
            Incident("second", "dqd", "goal", 13, "第二次进球", score="2-0", occurred_at=2040),
        ]
    )
    sources.current.score, sources.current.minute = "2-0", 13
    sources.current.report = [
        (11, "第11分钟，第一次进球详情（https://m.dongqiudi.com/article/3001.html）")
    ]
    clock[0] = 2160
    await engine.tick()
    assert len(sent) == 1 and len(rendered[0]) == 1
    assert rendered[0][0].score == "1-0"
    sources.current.incidents.append(
        Incident("gif:3002", "dqd", "goal", 13, "第二次进球详情", score="2-0")
    )
    sources.current.report.append(
        (13, "第13分钟，第二次进球详情（https://m.dongqiudi.com/article/3002.html）")
    )
    clock[0] = 2190
    await engine.tick()
    assert len(sent) == 2 and rendered[1][0].score == "2-0"
    assert all(event.kind == "goal" for batch in rendered for event in batch)


async def test_var_reversal_discards_a_goal_while_waiting_for_details(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    watch = await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2130
    await engine.tick()
    assert not sent
    sources.current.incidents, sources.current.score = [], "0-0"
    clock[0] = 2160
    await engine.tick()
    assert not any(item.incident.kind == "goal" for item in watch.pending.values())
    assert not sent and not rendered


async def test_wait_limit_and_retry_interval_are_configurable(rig):
    engine, sources, clock, rendered, sent = rig
    engine.report_wait_seconds, engine.report_retry_seconds = 240, 45
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    watch = await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    for moment, expected_retry in ((2130, 2175), (2175, 2220), (2220, 2250)):
        clock[0] = moment
        await engine.tick()
        assert not sent and not rendered
        assert next(iter(watch.pending.values())).retry_at == expected_retry
    clock[0] = 2250
    await engine.tick()
    assert len(sent) == 1


async def test_zero_report_wait_sends_at_original_event_delay(rig):
    engine, sources, clock, rendered, sent = rig
    engine.report_wait_seconds = 0
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2130
    await engine.tick()
    assert len(sent) == len(rendered) == 1


async def test_event_discovered_after_deadline_is_sent_without_restarting_wait(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    await begin(rig)
    sources.current.incidents = [goal(source="dqd")]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2250
    await engine.tick()
    assert len(sent) == len(rendered) == 1


async def test_estimated_event_time_survives_text_updates_without_extending_deadline(rig):
    engine, sources, clock, rendered, sent = rig
    sources.current.fixture = sources.fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    watch = await begin(rig)
    sources.current.incidents = [goal(source="dqd", occurred_at=None)]
    sources.current.score, sources.current.minute = "1-0", 12
    clock[0] = 2130
    await engine.tick()
    clock[0] = 2190
    await engine.tick()
    assert next(iter(watch.pending.values())).report_until == 2250
    sources.current.incidents[0].text = "修订后的球员姓名"
    clock[0] = 2220
    await engine.tick()
    assert next(iter(watch.pending.values())).report_until == 2250 and not sent
    clock[0] = 2250
    await engine.tick()
    assert len(sent) == len(rendered) == 1


async def test_legacy_already_sent_followup_task_is_discarded_on_upgrade(rig):
    from matchmate.models import Pending

    engine, sources, clock, _, sent = rig
    watch = await begin(rig)
    watch.pending["espn:old"] = Pending(
        goal(event_id="old"), 2130, report_only=True, report_until=2500
    )
    engine.store.save(engine.watches)
    restarted = WatchEngine(sources, engine.store, engine.render, engine.send, now=lambda: clock[0])
    assert not restarted.watches[watch.id].pending
    clock[0] = 2300
    await restarted.tick()
    assert not sent
