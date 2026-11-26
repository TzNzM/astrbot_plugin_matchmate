"""Read a single public fixture without creating subscriptions or sending messages."""

import asyncio
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from matchmate.http import JsonClient  # noqa: E402
from matchmate.providers import ESPN, Dongqiudi  # noqa: E402


async def main():
    if len(sys.argv) != 3 or sys.argv[1] not in {"espn", "dqd"}:
        raise SystemExit("Usage: python tools/smoke.py espn|dqd NUMERIC_MATCH_ID")
    client = JsonClient()
    try:
        provider = ESPN(client) if sys.argv[1] == "espn" else Dongqiudi(client)
        snapshot = await provider.snapshot(sys.argv[2])
        print(
            json.dumps(
                {
                    "source": snapshot.fixture.source,
                    "match": snapshot.fixture.title,
                    "state": snapshot.state,
                    "minute": snapshot.minute,
                    "major_events": len(snapshot.incidents),
                    "has_report": bool(snapshot.report),
                    "events_with_wallclock": sum(
                        item.occurred_at is not None for item in snapshot.incidents
                    ),
                },
                ensure_ascii=True,
                indent=2,
            )
        )
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
