"""ESPN events and Dongqiudi reports, normalized behind one small interface."""

from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlencode

from .aliases import matches_query, normalize_team
from .http import JsonClient, SourceError
from .models import Fixture, Incident, Snapshot, parse_timestamp

CHINA = timezone(timedelta(hours=8))
DEFAULT_LEAGUES = [
    "eng.1",
    "esp.1",
    "ger.1",
    "ita.1",
    "fra.1",
    "uefa.champions",
    "uefa.europa",
    "uefa.europa.conf",
    "fifa.world",
    "chn.1",
]


def match_minute(display: str, value: float = 0) -> int:
    parts = re.findall(r"\d+", str(display))
    return sum(map(int, parts[:2])) if parts else math.ceil(float(value or 0) / 60)


def validate_id(value: str) -> str:
    if not re.fullmatch(r"\d{1,14}", str(value)):
        raise ValueError("比赛 ID 必须为数字")
    return str(value)


def event_kind(text: str, *, scoring: bool = False) -> str:
    value = text.lower().replace("_", " ").replace("-", " ")
    if re.search(r"\b(?:var|fvs)\b", value) or any(
        term in value
        for term in ("cancel", "disallow", "video review", "review", "无效", "取消", "改判")
    ):
        return "var"
    if any(term in value for term in ("red card", "second yellow", "红牌", "两黄", "染红", "罚下")):
        return "red_card"
    if (
        scoring
        or (re.search(r"\bgoal\b", value) and "goal kick" not in value)
        or re.search(r"破门|扳平|反超|点射.*领先|(?:射|攻门|头球|推空门).*得手|首开纪录", value)
    ):
        return "goal"
    if "penalty" in value or re.search(
        r"判.*点球|送点|造点|点球.*(?:判|扑|失|罚|偏)|罚.*点球", value
    ):
        return "penalty"
    return ""


class ReportParser(HTMLParser):
    """Extract paragraph text, ignoring scripts, media, comments and page chrome."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self._buffer: list[str] = []
        self._ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self._ignored += 1
        if tag in {"p", "div", "br", "h2", "h3"}:
            self._flush()

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self._ignored = max(0, self._ignored - 1)
        if tag in {"p", "div", "h2", "h3"}:
            self._flush()

    def handle_data(self, data):
        if not self._ignored:
            self._buffer.append(data)

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
        if text:
            self.paragraphs.append(text)
        self._buffer.clear()

    def minute_paragraphs(self, body: str) -> list[tuple[int, str]]:
        self.feed(body)
        self._flush()
        output, seen = [], set()
        for paragraph in self.paragraphs:
            match = re.match(r"第\s*(\d+)(?:\s*[+＋]\s*(\d+))?\s*分钟[，,:：、\s]*(.*)", paragraph)
            if match and paragraph not in seen:
                output.append((int(match[1]) + int(match[2] or 0), paragraph))
                seen.add(paragraph)
        return output


class ESPN:
    def __init__(self, client: JsonClient, leagues: list[str] | None = None):
        self.client = client
        self.leagues = leagues or DEFAULT_LEAGUES
        self.preferred_host = "site.web.api.espn.com"

    def _hosts(self) -> list[str]:
        return [
            self.preferred_host,
            "site.api.espn.com"
            if self.preferred_host == "site.web.api.espn.com"
            else "site.web.api.espn.com",
        ]

    async def _scoreboard(self, league: str, day: str) -> dict:
        errors = []
        for host in self._hosts():
            try:
                payload = await self.client.get(
                    f"https://{host}/apis/site/v2/sports/soccer/{league}/scoreboard?dates={day}",
                    ttl=60,
                )
                if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
                    raise SourceError("Scoreboard is missing its events list")
                self.preferred_host = host
                return payload
            except (SourceError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"{host}: {exc}")
        raise SourceError("ESPN scoreboard unavailable: " + "; ".join(errors))

    async def match_fixture(self, fixture: Fixture, custom=None) -> Fixture | None:
        if not fixture.kickoff:
            return None
        candidates = await self.fixtures(datetime.fromtimestamp(fixture.kickoff, CHINA).date())
        matches = [
            item
            for item in candidates
            if abs(item.kickoff - fixture.kickoff) < 1200
            and normalize_team(item.home, custom) == normalize_team(fixture.home, custom)
            and normalize_team(item.away, custom) == normalize_team(fixture.away, custom)
        ]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def fixture(event: dict, league: str = "all") -> Fixture:
        competition = (event.get("competitions") or [{}])[0]
        competitors = competition.get("competitors") or []
        home = next((x for x in competitors if x.get("homeAway") == "home"), {})
        away = next((x for x in competitors if x.get("homeAway") == "away"), {})
        if not event.get("id") or not home or not away:
            raise SourceError("ESPN fixture is missing participants or ID")
        urls = event.get("links") or []
        return Fixture(
            id=validate_id(str(event["id"])),
            source="espn",
            league=league,
            home=home.get("team", {}).get("displayName", "主队"),
            away=away.get("team", {}).get("displayName", "客队"),
            kickoff=parse_timestamp(event.get("date") or competition.get("date")) or 0,
            url=next((x.get("href", "") for x in urls if "summary" in x.get("rel", [])), ""),
        )

    async def fixtures(self, day: date, league: str = "all") -> list[Fixture]:
        if not re.fullmatch(r"[a-z0-9_.-]{1,40}", league):
            raise ValueError("联赛标识格式不正确")
        # ESPN calendar days do not share China's midnight. Query both dates.
        dates = [(day - timedelta(days=1)).strftime("%Y%m%d"), day.strftime("%Y%m%d")]
        output: dict[str, Fixture] = {}
        successes = 0
        for date_value in dates:
            try:
                payload = await self._scoreboard(league, date_value)
                successes += 1
            except SourceError:
                if league != "all":
                    continue
                # The aggregate feed does not support every dated query.
                groups = await asyncio.gather(
                    *(self.fixtures(day, item) for item in self.leagues), return_exceptions=True
                )
                for group in groups:
                    if isinstance(group, list):
                        for fixture in group:
                            output[fixture.id] = fixture
                if output:
                    return list(output.values())
                raise SourceError("ESPN schedule is temporarily unavailable") from None
            for event in payload.get("events", []):
                try:
                    fixture = self.fixture(event, league)
                except (SourceError, ValueError):
                    continue
                if fixture.kickoff and datetime.fromtimestamp(fixture.kickoff, CHINA).date() == day:
                    output[fixture.id] = fixture
        if not successes:
            raise SourceError("ESPN schedule is temporarily unavailable")
        return sorted(output.values(), key=lambda fixture: fixture.kickoff)

    @staticmethod
    def parse(payload: dict, fixture_id: str, league: str = "all") -> Snapshot:
        header = payload.get("header") or {}
        fixture = ESPN.fixture(header, league)
        if fixture.id != fixture_id:
            raise SourceError("ESPN returned a different fixture")
        competition = header["competitions"][0]
        status = competition.get("status") or {}
        status_type = status.get("type") or {}
        code = status_type.get("name", "").upper()
        state = status_type.get("state", "pre")
        if "HALFTIME" in code or "HALF_TIME" in code:
            state = "halftime"
        elif any(item in code for item in ("POSTPON", "CANCEL", "ABANDON", "SUSPEND")):
            state = "paused"
        elif state == "post":
            state = "finished"
        elif state == "in":
            state = "live"
        competitors = competition.get("competitors") or []
        sides = {str(item.get("id")): item.get("homeAway", "") for item in competitors}
        scores = {item.get("homeAway"): str(item.get("score", "0")) for item in competitors}
        events = []
        for entry in payload.get("keyEvents") or []:
            if entry.get("shootout"):
                continue
            event_type = entry.get("type") or {}
            description = entry.get("text") or entry.get("shortText") or event_type.get("text", "")
            kind = event_kind(
                event_type.get("text", "") + " " + description,
                scoring=bool(entry.get("scoringPlay")),
            )
            if not kind or not entry.get("id"):
                continue
            clock = entry.get("clock") or {}
            score_match = re.search(r"Goal!\s+.+?\s+(\d+),\s+.+?\s+(\d+)\.", description)
            participants = entry.get("participants") or []
            events.append(
                Incident(
                    id=str(entry["id"]),
                    source="espn",
                    kind=kind,
                    minute=match_minute(clock.get("displayValue", ""), clock.get("value", 0)),
                    text=description[:1200],
                    side=sides.get(str((entry.get("team") or {}).get("id")), ""),
                    player=(
                        participants[0].get("athlete", {}).get("displayName", "")
                        if participants
                        else ""
                    ),
                    occurred_at=parse_timestamp(entry.get("wallclock")),
                    score=f"{score_match[1]}-{score_match[2]}" if score_match else "",
                )
            )
        return Snapshot(
            fixture=fixture,
            state=state,
            minute=max(
                match_minute(status.get("displayClock", ""), status.get("clock", 0)),
                max((item.minute for item in events), default=0),
                90 if state == "finished" else 0,
            ),
            incidents=events,
            score=f"{scores.get('home', '0')}-{scores.get('away', '0')}",
            fetched_at=time.time(),
            period=int(status.get("period") or (2 if state == "finished" else 0)),
        )

    async def snapshot(self, fixture_id: str, league: str = "all") -> Snapshot:
        validate_id(fixture_id)
        if not re.fullmatch(r"[a-z0-9_.-]{1,40}", league):
            raise ValueError("联赛标识格式不正确")
        errors = []
        for host in self._hosts():
            url = f"https://{host}/apis/site/v2/sports/soccer/{league}/summary?event={fixture_id}"
            if host == "site.web.api.espn.com":
                url += "&contentorigin=espn&lang=en&region=us"
            try:
                snapshot = self.parse(await self.client.get(url, ttl=5), fixture_id, league)
                self.preferred_host = host
                return snapshot
            except (SourceError, KeyError, TypeError, ValueError) as exc:
                errors.append(f"{host}: {exc}")
        raise SourceError("ESPN detail unavailable: " + "; ".join(errors))


class Dongqiudi:
    def __init__(self, client: JsonClient):
        self.client = client

    async def fixtures(self, day: date) -> list[Fixture]:
        query = urlencode({"p": f"/zhanbao/saicheng/{day.isoformat()}"})
        data = await self.client.get(f"https://m.dongqiudi.com/_zb/api/page?{query}", ttl=60)
        output = []
        for group in data.get("groups") or []:
            for item in group.get("m") or []:
                if not item.get("id"):
                    continue
                output.append(
                    Fixture(
                        id=validate_id(str(item["id"])),
                        source="dqd",
                        home=item.get("a", ""),
                        away=item.get("b", ""),
                        kickoff=parse_timestamp(item.get("iso")) or 0,
                        league=str(group.get("cid", "")),
                        url=f"https://m.dongqiudi.com/matchDetail/{item['id']}/situation",
                    )
                )
        return output

    async def match_fixture(self, fixture: Fixture, custom=None) -> str:
        if not fixture.kickoff:
            return ""
        candidates = await self.fixtures(datetime.fromtimestamp(fixture.kickoff, CHINA).date())
        matched = [
            item
            for item in candidates
            if abs(item.kickoff - fixture.kickoff) < 1200
            and normalize_team(item.home, custom) == normalize_team(fixture.home, custom)
            and normalize_team(item.away, custom) == normalize_team(fixture.away, custom)
        ]
        return matched[0].id if len(matched) == 1 else ""

    async def report(self, article_id: str) -> list[tuple[int, str]]:
        validate_id(article_id)
        data = await self.client.get(
            f"https://api.dongqiudi.com/v2/article/detail/{article_id}?check_status=1&platform=iphone",
            ttl=20,
        )
        article = data.get("data") or {}
        if data.get("code") != 0 or str(article.get("article_id")) != article_id:
            raise SourceError("Dongqiudi report is unavailable")
        # Do not compare response ETags/d/visit_total: they change without edits.
        return ReportParser().minute_paragraphs(str(article.get("body") or ""))

    async def _match_header(self, fixture_id: str) -> dict:
        """Prefer the endpoint used by today's website; retain the legacy route."""
        try:
            data = await self.client.get(
                f"https://api.dongqiudi.com/data/detail/match/{fixture_id}?platform=iphone&version=862",
                ttl=5,
            )
            sample = data.get("matchSample") or {}
            if str(sample.get("match_id")) != fixture_id:
                raise SourceError("Dongqiudi detail is missing the requested fixture")
            return {
                "match": {
                    "team_A": {"name": sample.get("team_A_name"), "score": sample.get("fs_A")},
                    "team_B": {"name": sample.get("team_B_name"), "score": sample.get("fs_B")},
                    "start_play": sample.get("start_play"),
                    "status": sample.get("status"),
                    "minute": sample.get("minute"),
                    "minute_extra": sample.get("minute_extra"),
                    "period": sample.get("minute_period"),
                    "half_score": f"{sample['hts_A']}-{sample['hts_B']}"
                    if sample.get("hts_A") not in (None, "")
                    and sample.get("hts_B") not in (None, "")
                    else "",
                }
            }
        except (SourceError, ValueError, KeyError, TypeError):
            return await self.client.get(
                f"https://api.dongqiudi.com/mobile/match/situation/{fixture_id}", ttl=5
            )

    @staticmethod
    def overview_events(
        data: dict, fixture: Fixture
    ) -> tuple[list[Incident], list[tuple[int, str]], str]:
        """The actual '比赛动态' lives in overview.gifCollection, not match.live."""
        codes = {
            "G": "goal",
            "PG": "goal",
            "OG": "goal",
            "RC": "red_card",
            "R": "red_card",
            "YR": "red_card",
            "Y2C": "red_card",
            "PM": "penalty",
            "P": "penalty",
            "VAR": "var",
        }
        timeline = []
        for clock, group in (data.get("events") or {}).items():
            for side, key in (("home", "teamAEvents"), ("away", "teamBEvents")):
                for index, item in enumerate(group.get(key) or []):
                    code = str(item.get("code") or "")
                    kind = codes.get(code) or event_kind(str(item.get("reason") or ""))
                    if not kind:
                        continue
                    display_minute = str(group.get("minute") or clock)
                    minute = match_minute(display_minute)
                    if "+" not in display_minute:
                        minute += int(item.get("minute_extra") or 0)
                    player = str(item.get("person") or "球员待确认")
                    label = {
                        "goal": "进球",
                        "red_card": "被红牌罚下",
                        "penalty": "点球事件",
                        "var": "VAR判罚",
                    }[kind]
                    if code == "PM":
                        label = "点球未进"
                    score = str(item.get("score") or "")
                    timeline.append(
                        Incident(
                            id=f"timeline:{side}:{minute}:{code}:{item.get('person_id') or index}",
                            source="dqd",
                            kind=kind,
                            minute=minute,
                            side=side,
                            player=player,
                            score=score if kind == "goal" else "",
                            text=f"{player}{label}"
                            + (f"，比分{score}" if score else "")
                            + (f"；{item['reason']}" if item.get("reason") else ""),
                        )
                    )
        gifs, paragraphs = [], []
        for item in data.get("gifCollection") or []:
            if str(item.get("match_id")) != fixture.id or not str(item.get("id", "")).isdigit():
                continue
            minute = match_minute(str(item.get("time") or ""))
            title = str(item.get("title") or "").strip()
            if not minute or not title:
                continue
            article_id = str(item["id"])
            paragraphs.append(
                (
                    minute,
                    f"第{minute}分钟，{title}（https://m.dongqiudi.com/article/{article_id}.html）",
                )
            )
            kind = event_kind(title)
            nearby = [
                event
                for event in timeline
                if abs(event.minute - minute) <= 1 and (not kind or event.kind == kind)
            ]
            if (
                not kind
                and item.get("score")
                and any(event.kind == "goal" and event.score == item["score"] for event in nearby)
            ):
                kind = "goal"
            if not kind:
                continue
            nearby = [event for event in nearby if event.kind == kind]
            gifs.append(
                Incident(
                    id="gif:" + article_id,
                    source="dqd",
                    kind=kind,
                    minute=minute,
                    text=title[:1200],
                    side=nearby[0].side if len(nearby) == 1 else "",
                    score=str(item.get("score") or "") if kind == "goal" else "",
                )
            )
        archive = data.get("archive") or {}
        reference = str(archive.get("scheme") or "") if isinstance(archive, dict) else ""
        match = re.search(r"(?:dongqiudi:///news/|/article/)(\d+)", reference)
        return (
            sorted(gifs + timeline, key=lambda event: event.minute),
            paragraphs,
            match[1] if match else "",
        )

    async def snapshot(self, fixture_id: str, *, with_report: bool = True) -> Snapshot:
        validate_id(fixture_id)
        payload = await self._match_header(fixture_id)
        match = payload.get("match") or {}
        if not match.get("team_A") or not match.get("team_B"):
            raise SourceError("Dongqiudi fixture is missing participants")
        teams = [match["team_A"], match["team_B"]]
        fixture = Fixture(
            id=fixture_id,
            source="dqd",
            home=teams[0].get("name", ""),
            away=teams[1].get("name", ""),
            kickoff=parse_timestamp(str(match.get("start_play", "")).replace(" ", "T") + "+00:00")
            or 0,
            url=f"https://m.dongqiudi.com/matchDetail/{fixture_id}/situation",
        )
        minute = int(match.get("minute") or 0) + int(match.get("minute_extra") or 0)
        period = match.get("period", "")
        state = {"Playing": "live", "Played": "finished", "Fixture": "pre"}.get(
            match.get("status"), "paused"
        )
        if period == "HT":
            state = "halftime"
        report_errors = []
        try:
            overview = await self.client.get(
                f"https://api.dongqiudi.com/data/overview/match/{fixture_id}", ttl=5
            )
        except SourceError as exc:
            overview = {}
            report_errors.append(f"比赛动态读取失败：{exc}")
        incidents, dynamic_paragraphs, archive_id = self.overview_events(overview, fixture)
        article_id = str((match.get("live") or {}).get("match_article_id") or "")
        if article_id == "0":
            article_id = ""
        article_id = archive_id or article_id
        paragraphs = []
        if article_id and with_report:
            try:
                paragraphs = await self.report(article_id)
            except SourceError as exc:
                report_errors.append(f"整篇战报读取失败：{exc}")
        report_keys = set()
        for event_minute, paragraph in paragraphs:
            kind = event_kind(paragraph)
            if not kind:
                continue
            if any(
                event.kind == kind and abs(event.minute - event_minute) <= 1 for event in incidents
            ):
                continue
            score_match = re.search(r"(?<!\d)(\d+)\s*[-比:]\s*(\d+)(?!\d)", paragraph)
            report_key = f"report:{event_minute}:{kind}:{score_match[0] if score_match else ''}"
            if report_key in report_keys:
                continue
            report_keys.add(report_key)
            incidents.append(
                Incident(
                    id=report_key,
                    source="dqd",
                    kind=kind,
                    minute=event_minute,
                    text=paragraph[:1200],
                    # Editorial score order can follow either team's perspective.
                    # Canonical home-away scores are attached by the engine.
                    score="",
                )
            )
        # Even without an editorial report, cumulative red-card counts can change.
        statistics = (
            overview.get("statistics") or (payload.get("info") or {}).get("statistics") or {}
        )
        red_stat = next(
            (item for item in statistics.get("list", []) if item.get("type") == "红牌"), {}
        )
        has_reported_red = any(item.kind == "red_card" for item in incidents)
        for side, field_name in [("home", "team_A"), ("away", "team_B")]:
            if has_reported_red:
                break
            count = int((red_stat.get(field_name) or {}).get("value") or 0)
            for number in range(1, min(count, 10) + 1):
                incidents.append(
                    Incident(
                        id=f"red_count:{side}:{number}",
                        source="dqd",
                        kind="red_card",
                        minute=minute,
                        text=f"{'主队' if side == 'home' else '客队'}累计红牌数更新为{number}张；具体球员与判罚过程尚待确认。",
                        side=side,
                    )
                )
        return Snapshot(
            fixture=fixture,
            state=state,
            minute=minute,
            incidents=incidents,
            score=f"{teams[0].get('score') or teams[0].get('fs') or '0'}-{teams[1].get('score') or teams[1].get('fs') or '0'}",
            article_id=article_id,
            report=dynamic_paragraphs + paragraphs,
            fetched_at=time.time(),
            period={"1H": 1, "HT": 1, "2H": 2, "FT": 2, "ET1": 3, "ET2": 4}.get(period, 0),
            halftime_score=str(match.get("half_score") or ""),
            report_error="；".join(report_errors)[:400],
        )


class Sources:
    def __init__(self, client: JsonClient, leagues=None, aliases=None, primary_source: str = "dqd"):
        self.client = client
        self.espn = ESPN(client, leagues)
        self.dqd = Dongqiudi(client)
        self.aliases = aliases or {}
        if primary_source not in {"dqd", "espn"}:
            raise ValueError("主数据源仅支持 dqd 或 espn")
        self.primary_source = primary_source

    async def search(self, query: str, day: date, source: str = "auto") -> list[Fixture]:
        if source not in {"auto", "espn", "dqd"}:
            raise ValueError("数据源仅支持 auto、espn 或 dqd")
        if source == "auto":
            primary_error = False
            try:
                fixtures = await self.search(query, day, self.primary_source)
                if fixtures:
                    return fixtures
            except SourceError:
                primary_error = True
            try:
                return await self.search(
                    query, day, "espn" if self.primary_source == "dqd" else "dqd"
                )
            except SourceError:
                if primary_error:
                    raise SourceError("ESPN 与懂球帝赛程暂时均不可用，请稍后重试") from None
                raise
        provider = self.dqd if source == "dqd" else self.espn
        fixtures = await provider.fixtures(day)
        return [
            item
            for item in fixtures
            if not query or matches_query(item.home, item.away, query, self.aliases)
        ]

    async def snapshot(
        self, fixture: Fixture, dqd_id: str = "", *, alternate: Fixture | None = None
    ) -> Snapshot:
        if fixture.source == "dqd":
            try:
                return await self.dqd.snapshot(fixture.id)
            except SourceError:
                if alternate and alternate.source == "espn":
                    return await self.espn.snapshot(alternate.id, alternate.league)
                raise
        try:
            return await self.espn.snapshot(fixture.id, fixture.league)
        except SourceError:
            if dqd_id:
                return await self.dqd.snapshot(dqd_id)
            raise

    async def evidence(self, snapshot: Snapshot, events: list[Incident], dqd_id: str) -> list[str]:
        """Return only nearby event paragraphs, never the report's final-score intro."""
        paragraphs = snapshot.report
        article_id = snapshot.article_id
        incidents = snapshot.incidents
        if dqd_id and not paragraphs:
            try:
                alternate = await self.dqd.snapshot(dqd_id)
                paragraphs = alternate.report
                article_id = alternate.article_id
                incidents = alternate.incidents
            except SourceError:
                pass
        phase = next((event for event in events if event.kind in {"halftime", "fulltime"}), None)
        if phase:
            cutoff = (
                min(45, phase.minute)
                if phase.kind == "halftime" and snapshot.period >= 2
                else phase.minute
            )
            result = [text for minute, text in paragraphs if minute <= cutoff][-12:]
            if article_id:
                result.insert(0, f"本场战报：https://m.dongqiudi.com/article/{article_id}.html")
            else:
                result.insert(
                    0, "本次未取得本场整篇战报链接；只总结已确认赛况，不声称网站没有战报。"
                )
            return result
        result = []
        for event in events:
            # Scoreboard, timeline and editorial clocks often differ. A linked
            # GIF for the same score is stronger evidence than a nearby minute.
            article_ids = {
                item.id[4:]
                for item in [event, *incidents]
                if item.id.startswith("gif:") and (item.key == event.key or event.same_moment(item))
            }
            exact = [
                text
                for _, text in paragraphs
                if any(f"/article/{article_id}.html" in text for article_id in article_ids)
            ]
            if exact:
                result.extend(exact)
                continue
            for minute, text in paragraphs:
                if abs(minute - event.minute) > 2 or event_kind(text) != event.kind:
                    continue
                if event.kind == "goal" and event.score:
                    scores = re.findall(r"(?<!\d)(\d+)\s*[-比:]\s*(\d+)(?!\d)", text)
                    if not any(f"{home}-{away}" == event.score for home, away in scores):
                        continue
                result.append(text)
        return list(dict.fromkeys(result))[:8]
