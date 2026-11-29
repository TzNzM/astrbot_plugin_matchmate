"""Check plugin registration against an installed AstrBot without starting the bot."""

import asyncio
import importlib
import json
import os
import pathlib
import sys
import tempfile
import time
from types import SimpleNamespace


async def check(module):
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.provider.register import llm_tools

    plugin = module.MatchMatePlugin(
        SimpleNamespace(get_llm_tool_manager=lambda: llm_tools),
        {"ai_reply": False, "espn_fallback": False},
    )
    assert plugin._reference("espn:123")[0:2] == ("espn", "123")
    assert plugin._reference("https://m.dongqiudi.com/matchDetail/456/live")[0:2] == ("dqd", "456")
    await plugin.initialize()
    assert plugin.engine is not None
    assert not plugin.engine.watches
    schemas = {}
    for tool in llm_tools.func_list:
        if tool.name.startswith("football_"):
            schemas[tool.name] = tool.parameters
    assert len(schemas) == 4, schemas
    assert "match_ref" in schemas["football_watch_match"]["properties"]
    assert "query" in schemas["football_watch_match"]["properties"]
    assert "day" in schemas["football_watch_match"]["properties"]
    assert "match_ref" not in schemas["football_watch_match"].get("required", [])
    assert "query" in schemas["football_find_matches"]["properties"]
    models = importlib.import_module(module.__package__ + ".matchmate.models")
    fixture = models.Fixture("123", "dqd", "中国U17", "法国U17", time.time() + 3600)

    class SyntheticSources:
        def __init__(self):
            self.dqd = self

        async def search(self, query, day, source):
            assert query == "中国U17" and source == "auto"
            return [fixture]

        async def snapshot(self, *args):
            return models.Snapshot(fixture, "pre", 0, score="0-0")

    try:
        plugin.sources = plugin.engine.sources = SyntheticSources()
        event = SimpleNamespace(
            message_str="开",
            unified_msg_origin="test:private:synthetic",
            get_sender_id=lambda: "synthetic-owner",
        )
        request = ProviderRequest(
            system_prompt="Original persona",
            func_tool=ToolSet([tool for tool in llm_tools.func_list if tool.name in schemas]),
            contexts=[{"role": "assistant", "content": "今晚中国U17对法国U17，要一起看吗？"}],
        )
        await plugin.inform_runtime(event, request)
        assert not plugin.engine.watches  # The hook never decides intent.
        assert "结合完整对话" in request.system_prompt
        result = await plugin.watch_match(event, query="中国U17")
        assert "后台观赛已开启" in result
        assert len(plugin.engine.watches) == 1  # The model-selected tool performs it.
        assert request.system_prompt.startswith("Original persona")
        assert "本轮实际可用工具" in request.system_prompt
        assert "中国U17" in request.contexts[0]["content"]
        status_request = ProviderRequest(system_prompt="", func_tool=request.func_tool)
        await plugin.inform_runtime(event, status_request)
        assert "中国U17" in status_request.system_prompt
        assert "4/4" in await plugin._diagnose(event)
        plugin.engine.stop(event.unified_msg_origin, event.get_sender_id())
        print(
            json.dumps(
                {
                    "registration": "ok",
                    "lifecycle": "ok",
                    "contextual_tool_watch": "ok",
                    "request_hook": "ok",
                    "tools": sorted(schemas),
                }
            )
        )
    finally:
        await plugin.terminate()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: ASTRBOT_PYTHON tools/check_astrbot.py PATH_TO_ASTRBOT_CORE")
    core = pathlib.Path(sys.argv[1]).resolve()
    root = pathlib.Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root.parent))
    sys.path.insert(0, str(core))
    # AstrBot may create relative cache directories while importing. Keep all of
    # them in a temporary working directory; never touch the running bot's data.
    with tempfile.TemporaryDirectory(prefix="matchmate-framework-") as temporary:
        previous = pathlib.Path.cwd()
        try:
            os.chdir(temporary)
            plugin_module = importlib.import_module(root.name + ".main")
            asyncio.run(check(plugin_module))
        finally:
            os.chdir(previous)
