# MatchMate for AstrBot

Watch an explicitly selected football match with your AstrBot companion. MatchMate prefers Dongqiudi by default, retains ESPN as a configurable alternative and mapped fallback, and responds with the current chat's persona after a configurable event-relative delay. Halftime and full-time reports are delivered once per watched match.

[中文说明](README.md)

## Features

- Explicit per-chat subscriptions; no automatic subscription to every match.
- Start by team names and date without finding numeric IDs. The default search tries Dongqiudi then ESPN; ambiguous matches require clarification.
- The chat model decides whether to start or stop a watch from the conversation, as with AstrBot's built-in future-task tool. Contextual consent needs no fixed phrase; the plugin validates parameters and ownership instead of checking the latest message for keywords. Event tracking does not need separate scheduled tasks.
- Goals, red cards, penalties and VAR updates, with a mid-match baseline to skip old incidents.
- Default 90-second polling and a target of 120 seconds **after the event**, not after discovery.
- Match goal details by linked incidents and score, accommodating different source clocks without using an unrelated adjacent shot. When details are missing at the target delay, recheck every 30 seconds and send one combined notification when ready. The default deadline is 180 seconds **from the event**, including the original delay; if it expires, send confirmed facts once. Data-only rechecks never call an LLM. Configure `report_wait_seconds` (default 180, range 0–600; zero disables extra waiting) and `report_retry_seconds` (default 30, range 15–120). The original event delay remains the earliest notification time. Retries and restarts do not extend the deadline.
- No model calls while polling. Optional AI reactions use the existing chat provider, persona and recent context. Plain-text mode makes no model calls at all.
- Halftime polling pause, final queue draining, persistent state, cancellation and bounded delivery retries.
- Configurable `primary_source` (`dqd` by default), unique cross-provider fixture mapping and two ESPN domain routes. No paid sports API or upstream API key is required.
- Halftime report after about two minutes; final report waits up to five minutes for an article, then uses confirmed facts if no full-report link was returned. Persistent phase markers prevent duplicates after restart.

## Install

Requires **AstrBot 4.29.x / Python 3.12+**. In AstrBot's plugin manager, install from:

```text
https://github.com/TzNzM/astrbot_plugin_matchmate
```

Alternatively upload the release ZIP. Dependencies are declared in `requirements.txt`. Use `/matchmate help` or `/看球 帮助` after installation. Command help and chat-facing defaults are in Chinese.

## Usage

```text
/matchmate search Arsenal tomorrow
/matchmate start Arsenal Chelsea tomorrow
/matchmate status
/matchmate stop all
/matchmate diagnose
```

Dates use Asia/Shanghai (UTC+8); explicit `YYYY-MM-DD` dates are supported. With a tool-capable model, simply ask to watch a specific team or age group together. `football_watch_match` accepts `query`, `day` and an optional source (`auto` by default), resolves IDs internally and starts only a unique fixture. A user can stop only subscriptions they started in the same chat.

Force Dongqiudi with `/matchmate start 中国U17 今天 dqd`. Advanced `espn:EVENT_ID` / `dqd:MATCH_ID` references and manual binding remain supported. Automatic cross-source binding requires compatible home/away team aliases and kickoff times. Extend `team_aliases` in plugin settings as `canonicalenglishname=Chinese alias|Other name` when needed.

LLM requests with football tools receive current watch state and recent candidates from the same user and chat. The model may use a short reply to accept an earlier proposal, resolve the match from context, and call the watch tool; no latest-message keyword gate or regex autostart is used. A successful tool result confirms the subscription. Diagnostics distinguish registered tools from tools actually exposed to the model. Persona tool restrictions are respected, and no LLM call is needed for direct commands.

Reload the plugin after updating and verify the **running** version using diagnostics. Dongqiudi discovery uses `data/overview/match/{id}`: `gifCollection` provides same-match live article IDs and minutes, `events` provides coded incidents, and `archive.scheme` identifies a full report. The old `match.live.match_article_id` field is only a fallback; an empty field never proves that the website has no report. AI generation falls back to factual text after 45 seconds.

## Costs and limitations

The plugin and its current sports data routes are free to access; the configured LLM provider may charge for AI responses. Set `ai_reply=false` for factual notifications without any LLM use.

These are internal website endpoints, not a contracted data feed. Coverage, latency, availability and access rules may change. Event-relative timing is best effort; missing timestamps require minute-level estimates. Some fixtures have no Dongqiudi editorial report. Platform adapters must support proactive messages.

State is stored in `data/plugin_data/astrbot_plugin_matchmate/state.json`, outside the installed plugin. Successful-send/commit crashes can cause a duplicate; delivery is not strictly exactly-once. Stale queued notifications are dropped after ten minutes. See the Chinese README for complete configuration and behavior details.

## Develop

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
python tools/package.py
```

The test suite uses synthetic data and never contacts the upstream services or an LLM. The optional `tools/smoke.py` performs a read-only source check. Provider adapters and the scheduler can be tested without AstrBot.

## Attribution and license

Integration structure follows the [AstrBot developer documentation](https://docs.astrbot.app/dev/star/plugin-new.html) and its [recommended template](https://github.com/Soulter/helloworld). Business logic is independently implemented. ESPN and Dongqiudi own their respective data; this project is not affiliated with them and does not bundle their reports or media.

Copyright 2026 TzNzM. Licensed under [GNU AGPL-3.0-only](LICENSE).
