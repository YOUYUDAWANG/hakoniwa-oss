"""Multi-choice evidence comes from visible options, not hidden routing values."""
import pytest

from hakoniwa.chat_interact import build_widget_card, resolve_widget_submission


@pytest.mark.parametrize("form", [False, True])
@pytest.mark.parametrize("index", [0, 1])
def test_selected_description_and_full_question_survive_multi(form, index):
    title = "同一批材料，请确认查证的对象和这次可以做的事。" * 3 + "对象是海港书展"
    options = [{"label": "这项", "description": desc, "value": "隐藏字段" * 40 + str(i)}
               for i, desc in enumerate(["只查资料，不发送", "只存草稿，不发布"])]
    options.append({"label": "列明依据", "value": "internal-id"})
    question = {"id": "scope", "prompt": "这次的范围", "multi": True, "options": options}
    card = build_widget_card(prompt=title, multi=True, options=options, questions=[question] if form else None)
    # Published IDs may have suffixes after normalization. Use the actual clicked values.
    values = [card["options"][2]["value"], card["options"][index]["value"]]
    body = {"answers": {"scope": values}} if form else {"values": values}
    summary, text, answers = resolve_widget_submission(card, {**body, "summary": "擅自扩大范围"})
    assert (answers["scope"] if form else answers) == {"values": values, "labels": ["列明依据", "这项"]}
    assert title in text
    for shown in (summary, text):
        assert shown.index("列明依据") < shown.index("这项") < shown.index(options[index]["description"])
        assert options[1 - index]["description"] not in shown
        assert not any(hidden in shown for hidden in ("隐藏字段", "internal-id", "擅自扩大范围"))


def test_long_multi_answer_does_not_cut_a_condition_in_half():
    desc = "查看这批资料的状态，" * 10 + "不要代发。"
    own = "仅限本轮，" * 28 + "先暂停。"
    card = build_widget_card(prompt="范围", multi=True, options=[{"label": "核对", "description": desc, "value": "check"}])
    summary, text, answers = resolve_widget_submission(card, {"values": ["check"], "custom": own})
    assert desc in text and own in text
    assert "详见回答" in summary and len(summary) <= 160
    assert answers["values"] == ["check", own]


@pytest.mark.parametrize("target", [{"t3_target": {"request": "test"}}, {"relayed_consent_id": "test"}])
def test_nonordinary_multi_keeps_original_contract(target):
    options = [{"label": "查证", "description": "只查不改", "value": "lookup"}]
    card = build_widget_card(prompt="本次范围", multi=True, options=options)
    summary, text, answers = resolve_widget_submission({**card, **target}, {"values": ["lookup"]})
    assert (summary, text) == ("查证", "（就「本次范围」我多选了：查证〔lookup〕）")
    assert answers == {"values": ["lookup"], "labels": ["查证"]}


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("mixed", [False, True])
def test_single_choice_inside_ordinary_form_distinguishes_same_label(index, mixed):
    venues = [{"label": "铺底", "value": "hidden-" * 12 + str(i), "description": name}
              for i, name in enumerate(("西会场", "东会场"))]
    questions = [{"id": "scope", "prompt": "素材", "multi": True, "options": ["照片", "音乐"]},
                 {"id": "venue", "prompt": "地点", "options": venues}]
    if not mixed:
        questions[0]["multi"] = False
    title = "确认本次会场和素材。" * 6 + "海港书展"
    card = build_widget_card(prompt=title, questions=questions)
    value = venues[index]["value"]
    body = {"answers": {"scope": ["音乐"] if mixed else "音乐", "venue": value}}
    summary, text, answers = resolve_widget_submission(card, body)
    assert title in text
    assert answers["venue"] == {"label": "铺底", "value": value}
    for shown in (summary, text):
        assert "音乐" in shown and venues[index]["description"] in shown
        assert "hidden-" not in shown and venues[1 - index]["description"] not in shown

    for other in (dict(card, t3_target={"request": "test"}), dict(card, relayed_consent_id="test")):
        legacy, reply, _ = resolve_widget_submission(other, body)
        assert legacy.endswith("铺底") and reply.endswith(f"铺底〔{value[:60]}〕")


@pytest.mark.parametrize("description", ["晨光海景", ""])
def test_ordinary_single_does_not_attribute_a_machine_identifier_to_the_person(description):
    options = [{"label": "封面甲", "value": "catalog-a", "description": "黄昏风景"},
               {"label": "封面乙", "value": "catalog-b", "description": description}]
    card = build_widget_card(prompt="选择封面", options=options)
    body = {"value": "catalog-b", "label": "不是选项"}
    summary, text, answers = resolve_widget_submission(card, body)
    assert answers is None
    for displayed in (summary, text):
        assert "封面乙" in displayed and description in displayed
        assert "catalog" not in displayed and "不是选项" not in displayed and "黄昏风景" not in displayed
    for other in (dict(card, t3_target={"request": "test"}), dict(card, relayed_consent_id="test")):
        assert resolve_widget_submission(other, body) == ("封面乙", "（就「选择封面」我选：封面乙〔catalog-b〕）", None)


@pytest.mark.parametrize("mode", ["single", "multi", "form"])
def test_outline_uses_complete_matching_visible_answer_only(mode):
    from hakoniwa.chat_interact import widget_outline

    title = "《萤火》试试哪版？" + "先比较纸质和色调。" * 10
    opts = [{"label": "暂时选这版", "description": desc, "value": f"pigment-{i}"}
            for i, desc in enumerate(("雾蓝色调", "藤黄色调"))]
    qs = [{"id": "tone", "prompt": "主色", "options": opts}] if mode == "form" else None
    card = build_widget_card(prompt=title, options=opts, questions=qs, multi=mode == "multi")
    for i, opt in enumerate(opts):
        value = opt["value"]
        body = {"value": value, "values": [value], "answers": {"tone": value}}
        chosen, text, answers = resolve_widget_submission(card, body)
        parent = dict(card, state="answered", chosen=chosen, answers=answers)
        line = widget_outline([parent], text)
        assert line == title[:10] + " · 暂时选这版·" + opt["description"]
        assert "pigment" not in line and len(line) <= 25
        for parts in ([], [card], [parent, parent], [dict(parent, t3_target={"id": 4})],
                      [dict(parent, relayed_consent_id="other")], [dict(parent, chosen="遮蔽")]):
            assert not widget_outline(parts, text)
        assert not widget_outline([parent], text.replace(opt["description"], opts[1-i]["description"]))
        assert not widget_outline([parent], text + "等一下")
        assert not widget_outline([parent], "先等等，边框换成细线。")
