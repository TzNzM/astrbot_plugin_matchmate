"""Chat-facing parsing and factual runtime hints, independent of AstrBot."""

import re
from dataclasses import dataclass

from . import __version__ as VERSION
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


def runtime_hint(visible: list[str], status: str) -> str:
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
        "把球队/年龄组填入 query，日期填入 day，source 默认 auto；插件自行查 ESPN，"
        "找不到会自动查懂球帝并取得比赛ID。用户只说U17或17比赛时，可先查候选，"
        "有多个候选只问是哪两队，不要擅自选择，也不要让用户找数字ID。"
        "必须收到工具返回的成功结果才说已开启；不能只口头答应，不能让用户再逐条通知进球。"
        "查状态用 football_watch_status，取消用 football_stop_watching。"
        "资料或普通比分讨论不代表同意开启。只需用原来的人设自然回复，技术ID无需展示给用户。\n"
    )
