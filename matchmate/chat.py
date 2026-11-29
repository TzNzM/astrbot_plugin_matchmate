"""Tool-facing context. The conversation model decides subscription intent."""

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


def query_parts(text: str) -> tuple[str, str, str]:
    """Parse explicit /看球 commands; natural language belongs to the model."""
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


def runtime_hint(visible: list[str], status: str, primary_source: str = "dqd") -> str:
    return (
        f"\n[看球搭子 MatchMate {VERSION} 运行状态]\n{status}\n"
        f"本轮实际可用工具：{', '.join(visible) or '无'}；"
        f"默认数据源：{'懂球帝' if primary_source == 'dqd' else 'ESPN'}。\n"
        "由你结合完整对话判断用户是否要开启或停止观赛，插件没有固定口令或当前句关键词限制。"
        "简短回复可以承接你此前的提议或用户此前的要求；普通讨论、拒绝、引用文字不代表授权。"
        "理解为同意且场次明确时直接调用football_watch_match，参数从上文取得；"
        "场次不清楚才询问，不能要求用户换成指定句式。"
        "必须收到工具返回的成功结果才说已开启；查状态用football_watch_status。"
        "没有观赛工具时不能声称已开启，可提示检查角色的工具设置或使用/看球指令。"
        "订阅后的事件轮询及中场/终场战报由插件负责，无需另建future_task，"
        "也无需用户逐条通知进球。不要让用户查数字ID。保持原有人设自然回复。\n"
    )
