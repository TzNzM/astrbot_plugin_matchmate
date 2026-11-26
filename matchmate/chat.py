"""Chat-facing parsing and factual runtime hints, independent of AstrBot."""

import re
from dataclasses import dataclass

from . import __version__ as VERSION
from .aliases import TEAM_ALIASES, normalize_team
from .models import Fixture

TOOL_NAMES = (
    "football_find_matches",
    "football_watch_match",
    "football_stop_watching",
    "football_watch_status",
)


@dataclass
class CandidateSelection:
    created_at: float
    fixtures: list[Fixture]
    watch_requested: bool

    @property
    def references(self) -> set[str]:
        return {f"{item.source}:{item.id}" for item in self.fixtures}


def automatic_watch_query(text: str, custom=None) -> tuple[str, str, str] | None:
    """Recognize a narrow, explicit request; uncertain text is left to the model."""
    if declines_watch(text) or re.search(
        r"上次|之前|当时|说过|答应过|为什么|怎么|例如|比如|示例|转发|[“”\"「」]", text
    ):
        return None
    action = re.search(
        r"陪(?:我|我们)?看|一起看|陪看|(?:帮我|给我|为我).{0,6}(?:跟踪|订阅|提醒)|"
        r"(?:开启|开始|订阅|跟踪).{0,5}(?:观赛|看球|比赛)|(?:进球|红牌|点球).{0,8}(?:提醒|通知|告诉)我",
        text,
        re.I,
    )
    if not action or re.search(r"后天|周[一二三四五六日天末]|星期|下周|\d+天后", text):
        return None
    dates = re.findall(r"\d{4}-\d{2}-\d{2}|今天|今晚|明天|明晚|昨天", text)
    if len(set(dates)) > 1:
        return None
    day = dates[0] if dates else "今天"
    ages = re.findall(r"(?i)u[ -]?(\d{2})(?!\d)|(?<!\d)(17|19|20|21|23)(?:岁)?(?=比赛)", text)
    age_values = {a or b for a, b in ages}
    if "国少" in text:
        age_values.add("17")
    if len(age_values) > 1:
        return None
    age = "U" + next(iter(age_values)) if age_values else ""
    teams = {}
    for canonical, aliases in {**TEAM_ALIASES, **(custom or {})}.items():
        for alias in [canonical, *aliases]:
            pattern = re.escape(alias)
            if alias.isascii():
                pattern = r"(?<![a-z])" + pattern + r"(?![a-z])"
            if re.search(pattern, text, re.I):
                teams[canonical] = alias
                break
    if "国少" in text:
        teams["china"] = "中国"
    if len(teams) > 2 or (
        len(teams) < 2 and re.search(r"对阵|对|迎战|\bvs\.?\b|[与和].{0,10}U\d", text, re.I)
    ):
        return None
    if teams:
        query = " ".join(
            name + age if age and age.lower() not in normalize_team(name).lower() else name
            for name in teams.values()
        )
    elif age:
        residue = text[action.start() :].lower()
        residue = re.sub(
            r"u[ -]?\d{2}|(?<!\d)(?:17|19|20|21|23)(?:岁)?|\d{4}-\d{2}-\d{2}", "", residue
        )
        for fragment in sorted(
            [
                "陪我看",
                "陪我们看",
                "一起看",
                "陪看",
                "请",
                "今天",
                "今晚",
                "明天",
                "明晚",
                "的",
                "比赛",
                "那场",
                "这场",
                "吧",
                "吗",
                "啊",
            ],
            key=len,
            reverse=True,
        ):
            residue = residue.replace(fragment, "")
        if re.sub(r"[\s，。！？,.!?]", "", residue):
            return None
        query = age
    else:
        return None
    return (
        query,
        day,
        "dqd" if "懂球帝" in text else ("espn" if re.search(r"\bespn\b", text, re.I) else "auto"),
    )


def query_parts(text: str) -> tuple[str, str, str]:
    day, source, query = "今天", "auto", []
    for word in text.split():
        if re.fullmatch(
            r"\d{4}-\d{2}-\d{2}|今天|今晚|明天|明晚|昨天|today|tomorrow|yesterday", word
        ):
            day = word
        elif word.lower() in {"auto", "espn", "dqd", "懂球帝"}:
            source = "dqd" if word == "懂球帝" else word.lower()
        else:
            query.append(word)
    return " ".join(query), day, source


def declines_watch(text: str) -> bool:
    return bool(
        re.search(
            r"(?:不|别|勿|无需).{0,5}(?:陪|一起|关注|订阅|提醒|跟踪|看|开启|开始)|"
            r"取消|停止|退订|\b(?:stop|unfollow|unsubscribe|don't|do not)\b",
            text,
            re.I,
        )
    )


def watch_intent(text: str) -> bool:
    if declines_watch(text):
        return False
    return bool(
        re.search(
            r"陪|一起|关注|订阅|提醒|跟踪|看球|看.{0,30}比赛|\b(?:watch|follow|subscribe)\b",
            text,
            re.I,
        )
    )


def selection_query(text: str) -> str:
    text = re.sub(r"[。！!，,？?\s]+$", "", text.strip())
    text = re.sub(r"^(?:那就|就|选择|选|是|我要看|我要)", "", text)
    text = re.sub(r"(?:的)?(?:那一场|这一场|那场比赛|这场比赛|那场|这场|比赛)?[吧啊]?$", "", text)
    return text.strip()


def confirms_selection(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"\s*(?:就这[个场]|这[个场]|对[的啊]?|是[的啊]?|确认|开始[吧]?|好[的啊]?|"
            r"第[一二三四五六七八九十\d]+[个场]|yes|start|confirm)[。！!，,\s]*",
            text,
            re.I,
        )
    )


def relevant_message(text: str) -> bool:
    return bool(
        re.search(
            r"足球|看球|比赛|进球|红牌|点球|u[ -]?\d{2}(?!\d)|国少|陪.{0,12}看|一起.{0,12}看|插件|工具|装[好上了]|matchmate",
            text,
            re.I,
        )
    )


def runtime_hint(visible: list[str], status: str, primary_source: str = "dqd") -> str:
    prefix = f"\n[看球搭子 MatchMate {VERSION} 运行状态]\n{status}\n"
    if "football_watch_match" not in visible:
        return prefix + (
            "插件已加载，但本轮请求未提供 football_watch_match 观赛工具。"
            "不要声称已开启后台跟踪；可用 /看球 诊断 检查，并在当前角色的工具设置中启用看球工具，"
            "或直接用 /看球 开始 球队名 今天。不要要求用户自己找懂球帝数字ID。\n"
        )
    return prefix + (
        f"本轮实际可用工具：{', '.join(visible)}。\n"
        "用户明确要求陪看、跟踪或提醒比赛时，调用 football_watch_match，"
        f"把球队/年龄组填入 query，日期填入 day，source 默认 auto；当前默认{'懂球帝' if primary_source == 'dqd' else 'ESPN'}优先，另一来源备用，自动取得比赛ID。用户只说U17或17比赛时，可先查候选，"
        "有多个候选只问是哪两队，不要擅自选择，也不要让用户找数字ID。"
        "必须收到工具返回的成功结果才说已开启；不能只口头答应，不能让用户再逐条通知进球。"
        "不要用future_task或半场/终场定时任务代替观赛订阅；重大事件轮询及中场/终场战报由看球插件自身负责。"
        "查状态用 football_watch_status，取消用 football_stop_watching。"
        "资料或普通比分讨论不代表同意开启。只需用原来的人设自然回复，技术ID无需展示给用户。\n"
    )
