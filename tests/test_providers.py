from datetime import UTC, datetime

import pytest

from matchmate.aliases import matches_query, normalize_team
from matchmate.http import JsonClient, SourceError
from matchmate.providers import ESPN, Dongqiudi, ReportParser, event_kind, match_minute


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
