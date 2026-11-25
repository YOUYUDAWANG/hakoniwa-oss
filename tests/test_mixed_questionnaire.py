import json
from pathlib import Path

from hakoniwa.chat_interact import build_widget_card, resolve_widget_submission


def test_clients_agree_with_server_on_mixed_questionnaire():
    sample = json.loads((Path(__file__).resolve().parents[1] / "clients/ios/Tests/MixedQuestionnaire.json").read_text())
    card = sample["card"]
    assert build_widget_card(prompt=card["prompt"], questions=card["questions"], card_id=card["id"]) == card
    summary, _, answers = resolve_widget_submission(card, sample["submission"])
    assert summary == "手机 / 排队、隔离"
    assert answers["where"]["value"] == "ios"
    assert answers["what"]["values"] == ["queue", "isolation"]
