"""Synthetic upstream examples: no private chats or full upstream reports."""

import copy

import pytest


@pytest.fixture
def espn_payload():
    return copy.deepcopy(
        {
            "header": {
                "id": "1001",
                "date": "2026-11-26T12:00Z",
                "competitions": [
                    {
                        "date": "2026-11-26T12:00Z",
                        "status": {
                            "displayClock": "23'",
                            "clock": 1380,
                            "type": {"state": "in", "name": "STATUS_SECOND_HALF"},
                        },
                        "competitors": [
                            {
                                "id": "1",
                                "homeAway": "home",
                                "score": "1",
                                "team": {"displayName": "Home"},
                            },
                            {
                                "id": "2",
                                "homeAway": "away",
                                "score": "0",
                                "team": {"displayName": "Away"},
                            },
                        ],
                    }
                ],
            },
            "keyEvents": [
                {
                    "id": "event1",
                    "type": {"text": "Goal"},
                    "scoringPlay": True,
                    "text": "Goal! Home 1, Away 0. Alvaro scores.",
                    "clock": {"displayValue": "21'", "value": 1220},
                    "team": {"id": "1"},
                    "participants": [{"athlete": {"displayName": "Alvaro"}}],
                    "wallclock": "2026-11-26T12:20:20Z",
                }
            ],
        }
    )
