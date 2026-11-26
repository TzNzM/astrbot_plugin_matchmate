"""Exercise the chat workflow with an AstrBot adapter stub, without an LLM."""

import asyncio
import importlib.util
import logging
import sys
import time
from datetime import date
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from matchmate.chat import (
    TOOL_NAMES,
    automatic_watch_query,
    confirms_selection,
    query_parts,
    relevant_message,
    watch_intent,
)
from matchmate.http import SourceError
from matchmate.models import Fixture
from matchmate.providers import Sources


@pytest.fixture
def plugin(monkeypatch):
    def decorator(*args, **kwargs):
        return lambda value: value

    class Star:
        def __init__(self, context):
            self.context = context

    modules = {
        name: ModuleType(name)
        for name in (
            "astrbot",
            "astrbot.api",
            "astrbot.api.event",
            "astrbot.api.provider",
            "astrbot.api.star",
        )
    }
    modules["astrbot.api"].AstrBotConfig = dict
    modules["astrbot.api"].logger = logging.getLogger("matchmate-test")
    modules["astrbot.api.event"].AstrMessageEvent = object
    modules["astrbot.api.event"].MessageChain = object
    modules["astrbot.api.event"].filter = SimpleNamespace(
        command=decorator, llm_tool=decorator, on_llm_request=decorator
    )
    modules["astrbot.api.provider"].ProviderRequest = object
    modules["astrbot.api.star"].Context = object
    modules["astrbot.api.star"].Star = Star
    modules["astrbot.api.star"].StarTools = object
    modules["astrbot.api.star"].register = decorator
    root = Path(__file__).resolve().parents[1]
    package = ModuleType("test_matchmate_plugin")
    package.__path__ = [str(root)]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("test_matchmate_plugin.main", root / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    instance = module.MatchMatePlugin(SimpleNamespace(), {})
    instance.engine = SimpleNamespace(watches={})
    instance.sources = SimpleNamespace(search=AsyncMock(return_value=[]))
    instance._start = AsyncMock(return_value="后台观赛已开启")
    return instance


def event(text, *, owner="user1", session="chat1"):
    return SimpleNamespace(
        message_str=text,
        unified_msg_origin=session,
        get_sender_id=lambda: owner,
        plain_result=lambda value: value,
    )


def fixture(fixture_id="123", home="中国U17", away="法国U17", source="dqd"):
    return Fixture(fixture_id, source, home, away, time.time() + 3600)


async def test_watch_by_team_name_resolves_id_internally(plugin):
    plugin.sources.search.return_value = [fixture()]
    answer = await plugin.watch_match(event("陪我看今晚的中国U17比赛"), query="中国U17", day="今晚")
    assert "已开启" in answer
    plugin._start.assert_awaited_once()
    assert plugin._start.await_args.args[1] == "dqd:123"
    assert plugin.sources.search.await_args.args[2] == "auto"


async def test_multiple_candidates_never_start_a_guessed_match(plugin):
    plugin.sources.search.return_value = [fixture(), fixture("124", "巴西U17", "英格兰U17")]
    answer = await plugin.watch_match(event("陪我看今晚的17比赛"), query="U17")
    assert "尚未开启" in answer and "多个候选" in answer
    assert "中国U17" in answer and "巴西U17" in answer
    assert "dqd:123" not in answer
    plugin._start.assert_not_awaited()


async def test_regular_discussion_and_explicit_optout_do_not_subscribe(plugin):
    for text in ["中国U17今天踢得怎么样", "不用陪我看比赛", "别给我发进球提醒", "不要开启看球订阅"]:
        await plugin.watch_match(event(text), query="中国U17")
    plugin.sources.search.assert_not_awaited()
    plugin._start.assert_not_awaited()


async def test_confirmation_only_uses_recent_candidates_of_same_user_and_chat(plugin):
    plugin.sources.search.return_value = [fixture()]
    await plugin.find_matches(event("陪我看今晚中国U17比赛"), "中国U17")
    answer = await plugin.watch_match(event("就这场"), match_ref="dqd:123")
    assert "已开启" in answer
    plugin._start.reset_mock()
    for owner, session, ref in [
        ("user2", "chat1", "dqd:123"),
        ("user1", "chat2", "dqd:123"),
        ("user1", "chat1", "dqd:999"),
    ]:
        await plugin.watch_match(event("就这场", owner=owner, session=session), match_ref=ref)
    plugin._start.assert_not_awaited()


async def test_expired_candidates_are_not_confirmation(plugin):
    plugin.sources.search.return_value = [fixture()]
    await plugin.find_matches(event("陪我看中国U17比赛"), "中国U17")
    plugin._candidates[("chat1", "user1")].created_at = time.monotonic() - 1801
    await plugin.watch_match(event("就这场"), match_ref="dqd:123")
    plugin._start.assert_not_awaited()


async def test_named_reply_to_ambiguous_watch_request_can_select_known_candidate(plugin):
    plugin.sources.search.return_value = [fixture(), fixture("124", "巴西U17", "英格兰U17")]
    await plugin.watch_match(event("陪我看今晚的17比赛"), query="U17")
    req = SimpleNamespace(
        system_prompt="人设", func_tool=SimpleNamespace(names=lambda: list(TOOL_NAMES))
    )
    await plugin.inform_runtime(event("中国那场"), req)
    assert "正在确认最近的候选" in req.system_prompt
    plugin._start.assert_awaited_once()
    plugin._start.reset_mock()
    plugin.sources.search.return_value = [fixture()]
    answer = await plugin.watch_match(event("中国U17那场"), query="中国U17")
    assert "已开启" in answer
    plugin._start.assert_awaited_once()


async def test_plain_schedule_query_does_not_authorize_followup_subscription(plugin):
    plugin.sources.search.return_value = [fixture()]
    await plugin.find_matches(event("中国U17今天有比赛吗"), "中国U17")
    await plugin.watch_match(event("好的"), match_ref="dqd:123")
    plugin._start.assert_not_awaited()


async def test_unrelated_reply_or_refusal_does_not_confirm_pending_watch(plugin):
    plugin.sources.search.return_value = [fixture()]
    await plugin.find_matches(event("陪我看中国U17比赛"), "中国U17")
    for text in ("今天吃面", "不用陪我看中国U17"):
        await plugin.watch_match(event(text), query="中国U17")
    plugin._start.assert_not_awaited()


async def test_command_accepts_names_without_exposing_ids(plugin):
    plugin.sources.search.return_value = [fixture()]
    answer = [item async for item in plugin.command(event("/看球 开始 中国U17 今天"))]
    assert answer == ["后台观赛已开启"]
    assert plugin._start.await_args.args[1] == "dqd:123"


async def test_runtime_hint_reflects_actual_toolset_and_preserves_persona(plugin):
    req = SimpleNamespace(
        system_prompt="原有人设", func_tool=SimpleNamespace(names=lambda: list(TOOL_NAMES))
    )
    await plugin.inform_runtime(event("装了，陪我看今晚的17比赛"), req)
    assert req.system_prompt.startswith("原有人设")
    assert "当前聊天没有已开启" in req.system_prompt
    assert "必须收到工具返回的成功结果" in req.system_prompt
    assert req.func_tool.names() == list(TOOL_NAMES)


async def test_disabled_tools_are_not_silently_added_or_claimed_available(plugin):
    req = SimpleNamespace(system_prompt="人设", func_tool=None)
    await plugin.inform_runtime(event("你装好看球工具了吗"), req)
    assert "未提供 football_watch_match" in req.system_prompt
    assert req.func_tool is None
    assert "不要声称已开启" in req.system_prompt


async def test_unrelated_chat_does_not_get_a_football_hint(plugin):
    req = SimpleNamespace(system_prompt="原有人设", func_tool=None)
    await plugin.inform_runtime(event("今晚吃什么"), req)
    assert req.system_prompt == "原有人设"


async def test_hook_reports_actual_subscriptions_in_this_chat_only(plugin):
    plugin.engine.watches = {
        "a": SimpleNamespace(session="chat1", fixture=fixture()),
        "b": SimpleNamespace(session="chat2", fixture=fixture("234", "Other", "Team")),
    }
    req = SimpleNamespace(
        system_prompt="", func_tool=SimpleNamespace(names=lambda: list(TOOL_NAMES))
    )
    await plugin.inform_runtime(event("现在呢"), req)
    assert "中国U17" in req.system_prompt and "Other" not in req.system_prompt


@pytest.mark.parametrize("primary", [[], SourceError("not available")])
async def test_auto_search_falls_back_to_dqd(primary):
    sources = Sources(None, primary_source="espn")
    if isinstance(primary, Exception):
        sources.espn.fixtures = AsyncMock(side_effect=primary)
    else:
        sources.espn.fixtures = AsyncMock(return_value=primary)
    sources.dqd.fixtures = AsyncMock(return_value=[fixture()])
    found = await sources.search("中国U17", date.today())
    assert [item.id for item in found] == ["123"]
    sources.dqd.fixtures.assert_awaited_once()


async def test_auto_search_prefers_espn_when_it_covers_match():
    sources = Sources(None, primary_source="espn")
    sources.espn.fixtures = AsyncMock(return_value=[fixture(source="espn")])
    sources.dqd.fixtures = AsyncMock()
    assert (await sources.search("中国U17", date.today()))[0].source == "espn"
    sources.dqd.fixtures.assert_not_awaited()


async def test_default_auto_search_prefers_dongqiudi_without_contacting_espn():
    sources = Sources(None)
    sources.dqd.fixtures = AsyncMock(return_value=[fixture()])
    sources.espn.fixtures = AsyncMock()
    assert (await sources.search("中国U17", date.today()))[0].source == "dqd"
    sources.espn.fixtures.assert_not_awaited()


@pytest.mark.parametrize("missing", [[], SourceError("temporarily unavailable")])
async def test_default_auto_search_falls_back_to_espn(missing):
    sources = Sources(None)
    sources.dqd.fixtures = (
        AsyncMock(side_effect=missing)
        if isinstance(missing, Exception)
        else AsyncMock(return_value=missing)
    )
    sources.espn.fixtures = AsyncMock(return_value=[fixture(source="espn")])
    assert (await sources.search("中国U17", date.today()))[0].source == "espn"


def test_command_date_source_and_natural_language_guards():
    assert query_parts("中国U17 明天 懂球帝") == ("中国U17", "明天", "dqd")
    assert query_parts("Arsenal Chelsea 今天") == ("Arsenal Chelsea", "今天", "auto")
    assert watch_intent("陪我看今晚的17比赛")
    assert not watch_intent("不用陪我看今晚的17比赛")
    assert confirms_selection("就这场")
    assert relevant_message("陪我看中国U17")


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("陪我看今晚中国U17比赛", "中国U17"),
        ("今晚中国U17对斐济U17一起看", "中国U17 斐济U17"),
        ("陪我看今晚的17比赛", "U17"),
        ("陪我看今晚阿森纳比赛", "阿森纳"),
    ],
)
def test_explicit_requests_can_be_resolved_without_model_tool_selection(text, query):
    actual = automatic_watch_query(text)
    assert actual is not None and actual[0] == query


@pytest.mark.parametrize(
    "text",
    [
        "中国U17进球了",
        "不用陪我看中国U17",
        "上次你说陪我看中国U17",
        "比如陪我看中国U17",
        "陪我看日本U17",
        "陪我看中国U17对火星U17",
        "陪我看下周中国U17",
        "陪我看中国U17和中国U20",
    ],
)
def test_uncertain_historical_or_unmatched_requests_do_not_autostart(text):
    assert automatic_watch_query(text) is None


async def test_explicit_request_starts_before_the_model_can_choose_a_wrong_scheduler(plugin):
    plugin.sources.search.return_value = [fixture()]
    req = SimpleNamespace(
        system_prompt="人设", func_tool=SimpleNamespace(names=lambda: list(TOOL_NAMES))
    )
    await plugin.inform_runtime(event("陪我看今晚中国U17比赛"), req)
    plugin._start.assert_awaited_once()
    assert "本轮看球插件已直接处理" in req.system_prompt
    assert "后台观赛已开启" in req.system_prompt
    assert "不得用future_task" in req.system_prompt


async def test_autostart_respects_excluded_tools(plugin):
    plugin.sources.search.return_value = [fixture()]
    req = SimpleNamespace(system_prompt="", func_tool=None)
    await plugin.inform_runtime(event("陪我看今晚中国U17比赛"), req)
    plugin._start.assert_not_awaited()


async def test_stalled_model_falls_back_to_factual_notification(plugin, monkeypatch):
    monkeypatch.setitem(plugin._render.__func__.__globals__, "AI_REPLY_TIMEOUT", 0.01)

    async def stall(**kwargs):
        await asyncio.Event().wait()

    plugin.context = SimpleNamespace(
        conversation_manager=SimpleNamespace(get_curr_conversation_id=AsyncMock(return_value=None)),
        persona_manager=SimpleNamespace(
            resolve_selected_persona=AsyncMock(return_value=(None, {"prompt": "人设"}, None, False))
        ),
        get_current_chat_provider_id=AsyncMock(return_value="test"),
        llm_generate=stall,
    )
    incident = SimpleNamespace(kind="goal", minute=6, text="比分更新为1-0", source="dqd")
    text = await plugin._render(SimpleNamespace(session="chat1", fixture=fixture()), [incident], [])
    assert "1-0" in text


async def test_phase_summary_preserves_report_link_even_if_model_omits_it(plugin):
    plugin.context = SimpleNamespace(
        conversation_manager=SimpleNamespace(get_curr_conversation_id=AsyncMock(return_value=None)),
        persona_manager=SimpleNamespace(
            resolve_selected_persona=AsyncMock(return_value=(None, {"prompt": "人设"}, None, False))
        ),
        get_current_chat_provider_id=AsyncMock(return_value="test"),
        llm_generate=AsyncMock(return_value=SimpleNamespace(completion_text="上半场1-0领先。")),
    )
    incident = SimpleNamespace(kind="halftime", minute=45, text="半场比分1-0", source="dqd")
    text = await plugin._render(
        SimpleNamespace(session="chat1", fixture=fixture()),
        [incident],
        ["本场战报：https://m.dongqiudi.com/article/4001.html"],
    )
    assert "本场战报：https://m.dongqiudi.com/article/4001.html" in text


async def test_phase_plain_text_labels_a_clip_as_related_dynamics(plugin):
    plugin.config["ai_reply"] = False
    incident = SimpleNamespace(kind="halftime", minute=45, text="半场比分1-0", source="dqd")
    text = await plugin._render(
        SimpleNamespace(session="chat1", fixture=fixture()),
        [incident],
        ["第20分钟，进球（https://m.dongqiudi.com/article/3001.html）"],
    )
    assert "相关动态：https://m.dongqiudi.com/article/3001.html" in text
    assert "本场战报：" not in text
