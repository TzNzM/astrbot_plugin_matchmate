import copy

import pytest

from matchmate.engine import WatchEngine
from matchmate.models import Fixture, Incident, Snapshot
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
    clock[0] = 2220
    await engine.tick()  # No editorial event appears; score is still 1-0.
    assert len(sent) == 1
    assert rendered[0][0].kind == "goal"
    assert watch.last_delivery == 2220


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
