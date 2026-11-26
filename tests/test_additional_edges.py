from matchmate.providers import ESPN, event_kind


def test_celebration_is_not_a_new_goal():
    assert event_kind("第59分钟，进球后的队员做出庆祝动作") == ""


def test_finished_espn_response_without_clock(espn_payload):
    espn_payload["header"]["competitions"][0]["status"] = {
        "type": {"name": "STATUS_FULL_TIME", "state": "post"}
    }
    snapshot = ESPN.parse(espn_payload, "1001")
    assert snapshot.state == "finished"
    assert snapshot.minute >= 90
    assert snapshot.period == 2
