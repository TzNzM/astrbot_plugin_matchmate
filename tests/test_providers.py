from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from matchmate.aliases import matches_query, normalize_team
from matchmate.http import JsonClient, SourceError
from matchmate.providers import ESPN, Dongqiudi, ReportParser, Sources, event_kind, match_minute


def test_espn_goal_wallclock_and_names(espn_payload):
    snapshot = ESPN.parse(espn_payload, "1001")
    event = snapshot.incidents[0]
    assert event.kind == "goal"  # Alvaro must not be interpreted as VAR.
    assert event.score == "1-0"
    assert event.side == "home"
    assert event.occurred_at == datetime(2026, 11, 26, 12, 20, 20, tzinfo=UTC).timestamp()


def test_wrong_fixture_is_rejected(espn_payload):
    with pytest.raises(SourceError):
        ESPN.parse(espn_payload, "9999")


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Goal Kick", ""),
        ("Yellow Card", ""),
        ("Second Yellow Card", "red_card"),
        ("Red Card", "red_card"),
        ("Goal Disallowed", "var"),
        ("VAR Review", "var"),
        ("Penalty - Missed", "penalty"),
    ],
)
def test_event_classification(name, kind):
    assert event_kind(name) == kind


def test_extra_time_and_halftime(espn_payload):
    assert match_minute("90'+4'", 5400) == 94
    assert match_minute("45+9") == 54
    espn_payload["header"]["competitions"][0]["status"]["type"]["name"] = "STATUS_HALFTIME"
    assert ESPN.parse(espn_payload, "1001").state == "halftime"


def test_report_extracts_minutes_and_ignores_summary_duplicates_and_scripts():
    body = """<p>最终比分3-0，赛后总结不应提前播报。</p>
    <p>第21分钟，主队破门，1-0领先。</p><p><img src="gif.gif"></p>
    <script>第99分钟，恶意内容</script><p>第21分钟，主队破门，1-0领先。</p>
    <p>第90+3分钟，客队球员两黄变一红。</p>"""
    result = ReportParser().minute_paragraphs(body)
    assert result == [
        (21, "第21分钟，主队破门，1-0领先。"),
        (93, "第90+3分钟，客队球员两黄变一红。"),
    ]


def test_aliases():
    assert normalize_team("曼联") == normalize_team("Manchester United")
    assert normalize_team("巴萨") == normalize_team("Barcelona")
    assert matches_query("Manchester United", "Sporting CP", "曼联 葡体")
    assert not matches_query("Manchester United", "Sporting CP", "阿森纳")
    assert normalize_team("中国U17") == normalize_team("China PR U-17")
    assert normalize_team("国少") == normalize_team("China U17")
    assert matches_query("China U17", "France U17", "中国U17")
    assert matches_query("中国U17", "法国U17", "17比赛")
    assert not matches_query("China", "France", "中国U17")
    assert not matches_query("China U20", "France U20", "中国U17")


async def test_http_rejects_arbitrary_urls():
    client = JsonClient()
    for url in ["http://127.0.0.1/", "https://example.com/", "file:///etc/passwd"]:
        with pytest.raises(SourceError):
            await client.get(url)


async def test_dqd_uses_match_article_id_not_highlights_id():
    class Client:
        async def get(self, url, **kwargs):
            if "article/detail" in url:
                assert "/222?" in url
                return {
                    "code": 0,
                    "data": {
                        "article_id": "222",
                        "d": "unstable",
                        "body": "<p>第21分钟，主队破门，1-0领先。</p>",
                    },
                }
            return {
                "match": {
                    "id": "999",
                    "team_A": {"name": "主队", "score": "1"},
                    "team_B": {"name": "客队", "score": "0"},
                    "start_play": "2026-11-26 12:00:00",
                    "status": "Playing",
                    "minute": "22",
                    "period": "1H",
                    "live": {"article_id": "111", "match_article_id": "222"},
                }
            }

    snapshot = await Dongqiudi(Client()).snapshot("50000999")
    assert snapshot.fixture.id == "50000999"  # Never infer IDs by adding/removing prefixes.
    assert snapshot.article_id == "222"
    assert snapshot.incidents[0].kind == "goal"


async def test_dqd_without_report_still_has_red_cards():
    class Client:
        async def get(self, url, **kwargs):
            return {
                "match": {
                    "team_A": {"name": "主队", "score": "0"},
                    "team_B": {"name": "客队", "score": "0"},
                    "start_play": "2026-11-26 12:00:00",
                    "status": "Playing",
                    "minute": "35",
                    "period": "1H",
                    "live": {"match_article_id": "0"},
                },
                "info": {
                    "statistics": {
                        "list": [{"type": "红牌", "team_A": {"value": 0}, "team_B": {"value": 1}}]
                    }
                },
            }

    snapshot = await Dongqiudi(Client()).snapshot("123")
    assert snapshot.article_id == ""
    assert snapshot.incidents[0].kind == "red_card"
    assert snapshot.incidents[0].side == "away"


def test_current_dqd_overview_finds_gif_articles_and_archive_without_legacy_link():
    from matchmate.models import Fixture

    fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    data = {
        "events": {
            "3": {
                "minute": "3",
                "teamAEvents": [
                    {"code": "G", "person": "球员甲", "person_id": "11", "score": "1-0"}
                ],
            },
            "18": {
                "minute": "18",
                "teamAEvents": [{"code": "PM", "person": "球员乙", "person_id": "12"}],
            },
        },
        "gifCollection": [
            {
                "id": 3001,
                "match_id": 1001,
                "time": "2",
                "title": "球员甲轻松推空门得手，主队1-0领先",
                "score": "1-0",
            },
            {
                "id": 3002,
                "match_id": 1001,
                "time": "17",
                "title": "造点，但点球被对手扑出，仍然1-0",
                "score": "1-0",
            },
            {"id": 9999, "match_id": 9999, "time": "20", "title": "别场比赛破门"},
        ],
        "archive": {"scheme": "dongqiudi:///news/4001", "title": "赛后战报"},
    }
    events, paragraphs, article = Dongqiudi.overview_events(data, fixture)
    assert article == "4001"
    assert events[0].key == "dqd:gif:3001" and events[0].kind == "goal"
    penalty = next(event for event in events if event.id == "gif:3002")
    assert penalty.kind == "penalty" and penalty.side == "home"
    assert penalty.score == ""  # A missed penalty is not another 1-0 goal.
    assert len(paragraphs) == 2
    assert "3002.html" in paragraphs[1][1]
    assert all("9999" not in row[1] for row in paragraphs)


async def test_current_dqd_endpoint_is_used_when_legacy_report_field_is_absent():
    class Client:
        async def get(self, url, **kwargs):
            if "/data/detail/" in url:
                return {
                    "matchSample": {
                        "match_id": "1001",
                        "team_A_name": "主队",
                        "team_B_name": "客队",
                        "fs_A": "1",
                        "fs_B": "0",
                        "start_play": "2026-11-26 15:00:00",
                        "minute": "5",
                        "status": "Playing",
                        "minute_period": "1H",
                    }
                }
            assert "/data/overview/match/1001" in url
            return {
                "gifCollection": [
                    {
                        "id": 3001,
                        "match_id": 1001,
                        "time": "3",
                        "title": "主队破门，1-0领先",
                        "score": "1-0",
                    }
                ]
            }

    snapshot = await Dongqiudi(Client()).snapshot("1001")
    assert snapshot.score == "1-0" and snapshot.article_id == ""
    assert snapshot.incidents[0].id == "gif:3001"
    assert snapshot.report and "3001.html" in snapshot.report[0][1]


async def test_espn_scoreboard_switches_domains_and_remembers_the_working_one(espn_payload):
    from datetime import date

    class Client:
        calls = []

        async def get(self, url, **kwargs):
            self.calls.append(url)
            if "site.api.espn.com" in url:
                raise SourceError("Upstream HTTP 403: site.api.espn.com")
            return {"events": [espn_payload["header"]]}

    client = Client()
    provider = ESPN(client)
    provider.preferred_host = "site.api.espn.com"
    fixtures = await provider.fixtures(date(2026, 11, 26), "uefa.europa.conf")
    assert [item.id for item in fixtures] == ["1001"]
    assert provider.preferred_host == "site.web.api.espn.com"
    assert sum("site.api.espn.com" in url for url in client.calls) == 1


async def test_espn_summary_uses_the_secondary_domain_when_one_is_forbidden(espn_payload):
    class Client:
        async def get(self, url, **kwargs):
            if "site.web.api.espn.com" in url:
                raise SourceError("Upstream HTTP 403")
            return espn_payload

    provider = ESPN(Client())
    snapshot = await provider.snapshot("1001")
    assert snapshot.fixture.id == "1001"
    assert provider.preferred_host == "site.api.espn.com"


async def test_forbidden_http_host_is_cooled_down_without_repeated_requests():
    class Response:
        status, headers = 403, {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class Session:
        closed, calls = False, 0

        def get(self, *args, **kwargs):
            self.calls += 1
            return Response()

    client = JsonClient()
    client.session = Session()
    with pytest.raises(SourceError, match="403"):
        await client.get("https://site.api.espn.com/example")
    with pytest.raises(SourceError, match="cooling down"):
        await client.get("https://site.api.espn.com/another")
    assert client.session.calls == 1


async def test_dqd_polling_falls_back_only_to_the_bound_espn_fixture():
    from matchmate.models import Fixture, Snapshot

    primary = Fixture("1001", "dqd", "主队", "客队", 1000)
    backup = Fixture("2001", "espn", "Home", "Away", 1000)
    sources = Sources(None)
    sources.dqd.snapshot = AsyncMock(side_effect=SourceError("temporary failure"))
    sources.espn.snapshot = AsyncMock(return_value=Snapshot(backup, "live", 50))
    result = await sources.snapshot(primary, alternate=backup)
    assert result.fixture.id == "2001"
    sources.espn.snapshot.assert_awaited_once_with("2001", "all")
    sources.espn.snapshot.reset_mock()
    with pytest.raises(SourceError):
        await sources.snapshot(primary)
    sources.espn.snapshot.assert_not_awaited()


async def test_phase_evidence_finds_report_link_and_excludes_later_half_goals():
    from matchmate.models import Fixture, Incident, Snapshot

    fixture = Fixture("1001", "dqd", "主队", "客队", 1000)
    snapshot = Snapshot(
        fixture,
        "live",
        52,
        article_id="4001",
        report=[(20, "上半场进球"), (50, "下半场进球")],
        period=2,
    )
    phase = Incident("phase:halftime", "dqd", "halftime", 48, "半场比分1-0")
    evidence = await Sources(None).evidence(snapshot, [phase], "")
    assert "4001.html" in evidence[0]
    assert "上半场进球" in evidence and "下半场进球" not in evidence


async def test_goal_evidence_uses_same_score_across_clocks_instead_of_adjacent_shot():
    from matchmate.models import Fixture, Incident, Snapshot

    goal = Incident("score:7-0", "dqd", "goal", 73, "比分更新为7-0", score="7-0")
    clip = Incident("gif:6700318", "dqd", "goal", 71, "万项推空门建功", score="7-0")
    snapshot = Snapshot(
        Fixture("1001", "dqd", "主队", "客队", 1000),
        "live",
        74,
        incidents=[clip],
        report=[
            (72, "第72分钟，小角度传中被挡出（https://m.dongqiudi.com/article/6700313.html）"),
            (
                71,
                "第71分钟，横传门前，万项推空门建功，7-0（https://m.dongqiudi.com/article/6700318.html）",
            ),
        ],
    )
    evidence = await Sources(None).evidence(snapshot, [goal], "")
    assert len(evidence) == 1 and "6700318.html" in evidence[0]
    assert "被挡出" not in evidence[0]


async def test_adjacent_unrelated_report_is_not_evidence_for_a_goal():
    from matchmate.models import Fixture, Incident, Snapshot

    snapshot = Snapshot(
        Fixture("1001", "dqd", "主队", "客队", 1000),
        "live",
        20,
        report=[(19, "第19分钟，射门被扑出"), (20, "第20分钟，点球未进，比分仍1-0")],
    )
    goal = Incident("g1", "dqd", "goal", 20, "比分1-0", score="1-0")
    assert await Sources(None).evidence(snapshot, [goal], "") == []


async def test_report_failure_is_visible_even_if_the_scoreboard_succeeds():
    class Client:
        async def get(self, url, **kwargs):
            if "/data/detail/" in url:
                return {
                    "matchSample": {
                        "match_id": "1001",
                        "team_A_name": "主队",
                        "team_B_name": "客队",
                        "fs_A": "1",
                        "fs_B": "0",
                        "minute": "20",
                        "status": "Playing",
                    }
                }
            raise SourceError("Upstream HTTP 403")

    snapshot = await Dongqiudi(Client()).snapshot("1001")
    assert snapshot.score == "1-0" and "403" in snapshot.report_error
