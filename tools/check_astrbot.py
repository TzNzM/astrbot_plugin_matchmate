"""Check plugin registration against an installed AstrBot without starting the bot."""

import asyncio
import importlib
import json
import os
import pathlib
import sys
import tempfile
from types import SimpleNamespace


async def check(module):
    plugin = module.MatchMatePlugin(SimpleNamespace(), {"ai_reply": False})
    assert plugin._reference("espn:123")[0:2] == ("espn", "123")
    assert plugin._reference("https://m.dongqiudi.com/matchDetail/456/live")[0:2] == ("dqd", "456")
    await plugin.initialize()
    assert plugin.engine is not None
    assert not plugin.engine.watches
    await plugin.terminate()
    from astrbot.core.provider.register import llm_tools

    schemas = {}
    for tool in llm_tools.func_list:
        if tool.name.startswith("football_"):
            schemas[tool.name] = tool.parameters
    assert len(schemas) == 4, schemas
    assert "match_ref" in schemas["football_watch_match"]["properties"]
    assert "query" in schemas["football_find_matches"]["properties"]
    print(json.dumps({"registration": "ok", "lifecycle": "ok", "tools": sorted(schemas)}))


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
