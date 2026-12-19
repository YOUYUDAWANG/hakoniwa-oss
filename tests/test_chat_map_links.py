"""导航的只读呈现。测试地标全为公开地点。"""

import copy

import pytest

from hakoniwa.chat_map_links import decorate

NAV = "https://www.google.com/maps/dir/?api=1&destination=35.681,139.767"
SEARCH = "https://www.google.com/maps/search/?api=1&query=東京駅+丸の内"
LINK = f"[步行导航]({NAV})"


def reply(mid, text):
    return {"id": mid, "parent_id": mid - 1, "role": "assistant", "status": "done",
            "parts": [{"type": "text", "text": text}]}


@pytest.mark.parametrize("text", [
    "東京駅", f"[搜索]({SEARCH})", f"!{LINK}", f"~~~md\n{LINK}\n~~~", f"    {LINK}", f"> {LINK}", f"出了站按这个写：`{LINK}`",
    f"|示例|\n|---|\n|{LINK}|", LINK.replace("www.google.com", "www.google.com.invalid"),
    LINK.replace("www.google.com", "user@example.com"), LINK.replace("https:", "http:"),
    LINK.replace("destination", "origin"), LINK.replace("35.681", "91"), LINK.replace("139.767", "190"),
    LINK.replace("35.681", "nan"), LINK.replace("35.681,139.767", "0,0"),
    LINK[:-1] + "&destination=35,139)", "[恶意](https://[badhost/maps?x=abc)",
])
def test_never_geocode_guess_or_follow_urls(text):
    message = reply(2, text)
    old = copy.deepcopy(message)
    decorate([message])
    assert message == old


def test_real_targets_only_and_no_duplicates_or_private_parameters():
    text = (f"- [步行]({NAV}&origin=PRIVATE)\n- {LINK}\n"
            "- [丸之内](https://maps.apple.com/?daddr=35.681%2C139.764&saddr=PRIVATE)")
    msg = reply(2, text)
    decorate([msg])
    decorate([msg])
    original, card = msg["parts"]
    assert original["text"] == text
    assert "PRIVATE" not in str(card)
    assert [(p["lat"], p["lon"]) for p in card["places"]] == [(35.681, 139.767), (35.681, 139.764)]
    for props in ({"role": "user"}, {"status": "failed"}, {"status": "streaming"}):
        other = reply(4, text) | props
        decorate([other])
        assert len(other["parts"]) == 1
    standalone = reply(8, LINK)
    standalone["parts"].append({"type": "place_map", "places": [], "id": "official"})
    decorate([standalone])
    assert standalone["parts"][1:] == [{"type": "place_map", "places": [], "id": "official"}]


def test_never_transfer_between_branches_or_different_destinations():
    first = reply(2, f"**東京駅**\n- [地图导航]({SEARCH})")
    ask = {"id": 3, "parent_id": 2, "role": "user"}
    second = reply(4, f"**東京駅** · 出口\n\n{LINK}")
    for turn in (
        [first, ask | {"parent_id": 1}, second], [first, ask, second | {"parent_id": 1}],
        [first, ask, reply(4, "**东京塔**\n" + LINK)],
        [first, ask, second | {"speaker": "another"}],
        [first, ask, second, reply(4, "**東京駅**内的另一个出口") | {"id": 7}],
        [first, ask, reply(4, f"**東京駅**\n{LINK}\n[二](https://maps.apple.com/?daddr=35.7,139.8)")],
    ):
        decorate(copy_of_turn := copy.deepcopy(turn))
        assert copy_of_turn[0] == first
