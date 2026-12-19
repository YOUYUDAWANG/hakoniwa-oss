"""曲绘的备选只留在构思阶段。评分别误用技术缺陷，单张与整批用同一选择逻辑。"""

import json

import pytest

from hakoniwa import atelier
from hakoniwa import music_art_ideas as ideas
from hakoniwa import music_art_selection as selection
from hakoniwa import music_song_art as art
from hakoniwa.seal import Sealer


def _take(moment, center="神情", scale="中景", *, full=True):
    shot = dict(center=center, motif=moment, scale=scale, language="彩铅", basis="副歌突然停顿",
                focus=moment, lead="她的眼神", layout="大片天光")
    if full:
        return dict(shot, summary=moment, subject="久川凪" + moment, scene=moment + "的地方", camera="低机位")
    return dict(shot, idea="久川凪" + moment)


def _board():
    return dict(_take("回望"), form="cinema", refs=[], style_key="pencil", alternate=_take("赶海", "空间", "远景"))


def test_single_picks_the_other_scene_without_mixing_two_prompts():
    doc = _board()
    repeat = selection.History("", [selection.Shot.from_doc(doc)], {})
    board = art.parse_board(json.dumps(doc), style="preset", memory=repeat, cast_names=["久川凪"])
    assert board["choice"] == "2/2" and board["summary"] == board["focus"] == "赶海"
    assert board["form"] == "cinema"
    prompt = atelier.compose_prompt(art.build_segments(subject="imas_cg", member_names=["久川凪"], style="preset", board=board))
    assert "赶海" in prompt and "回望" not in prompt and "2/2" not in prompt
    assert "alternate" not in board
    assert art.parse_board(json.dumps(doc), style="preset")["summary"] == "回望"


@pytest.mark.parametrize("wrong", [
    dict(subject="村人看海"), dict(lead=""), dict(basis=None), dict(form="poster"), dict(style_key="film"),
    dict(refs=[dict(url="https://untrusted.invalid/pic")]), dict(scale=""), dict(characters=["新角色"]),
])
def test_bad_alternate_does_not_displace_valid_shot(wrong):
    doc = _board()
    doc["alternate"].update(wrong)
    memory = selection.History("", [selection.Shot.from_doc(doc)], {})
    chosen = art.parse_board(json.dumps(doc), style="preset", memory=memory, cast_names=["久川凪"])
    assert chosen["summary"] == "回望" and chosen["refs"] == []


@pytest.mark.parametrize("count", [2, 3, 4, 9])
def test_plan_as_a_set_preserves_cast_style_order_and_only_expands_selected(count):
    full = count <= ideas.DIRECT_BOARD_MAX
    slots = [dict(form_options="cinema", choices=[], style_key=("film" if i % 2 else "pencil"),
                  cast_names=["久川凪"], allow_refs=False, who="久川凪", deck_hint="") for i in range(count)]
    moments = ["赶海", "摘花", "试音", "读书", "走神", "看烟火", "跳水", "拾荒", "猫打盹"]
    docs = [dict(_take("等车", full=full), form="cinema",
                 alternate=_take(moments[i], selection.CENTERS[(i + 1) % 7], selection.SCALES[i % 5], full=full)) for i in range(count)]
    out = ideas.parse_batch(dict(ideas=docs), slots)["ideas"]
    assert len(out) == count and sum(x["motif"] == "等车" for x in out) <= 1
    assert [x["style_key"] for x in out] == [s["style_key"] for s in slots]
    assert all(x["motif"] in x["idea"] and ("board" in x) == full for x in out)
    assert all(x["motif"] in x["board"]["subject"] for x in out if full)
    assert "alternate" not in art._form_system(dict(art_form="cinema"), expanding=True)


def test_unchanged_legacy_format_and_missing_alternate():
    slots = [dict(form_options="", choices=[], style_key="film", allow_refs=False)]
    old = ideas.parse_batch(dict(ideas=[dict(idea="旧格式")]), slots)["ideas"]
    assert old == [dict(idea="旧格式", style_key="film", characters=[])]
    assert "alternate" not in art._form_system({})
    single = _board()
    del single["alternate"]
    assert art.parse_board(json.dumps(single), style="preset", memory=selection.History("", [], {}))["summary"] == "回望"


@pytest.mark.asyncio(loop_scope="session")
async def test_votes_are_separate_from_history_and_read_back_after_user_changes(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        work = await c.fetchval("INSERT INTO atelier_works(title,author) VALUES ('trial','song_art') RETURNING id")

        async def sample(center, rating=0, defects=None, hidden=False, song=""):
            data = _take("上次的构思", center, "平面")
            p = {"composition": {"notes": sealer.seal(json.dumps(data)), "song": song}}
            v = await c.fetchval("INSERT INTO atelier_versions(work_id,params,segments) VALUES ($1, $2, '{}') RETURNING id", work, p)
            return await c.fetchval("""INSERT INTO atelier_images(version_id,role,content_type,rating,defect_tags,archived_at)
                    VALUES ($1, 'result','image/png',$2, $3, CASE WHEN $4 THEN now() END) RETURNING id""", v, rating, defects or [], hidden)

        first = await sample("空间", 5, song="first")
        await sample("空间", 4)
        await sample("物件", 1, ["手/多指"])
        await sample("物件", 2, ["肢体错位"])
        await sample("图形", 1, hidden=True)
        await sample("图形")
        await sample("图形", 5)
        await sample("意象", 3)
        await sample("意象", 1)
        await sample("动势")
        memory = await selection.history(c, sealer, personalize=True)
        assert set(memory.affinity) == {"空间", "意象"}
        assert memory.affinity["空间"] > 0 > memory.affinity["意象"]
        assert memory.recent[0].center == "动势"
        off = await selection.history(c, sealer, personalize=False)
        assert not off.affinity and off.recent == memory.recent
        assert selection.choose([_board()], selection.History("", [], memory.affinity), full=True,casts=[[]])[0]["motif"] == "赶海"
        await c.execute("UPDATE atelier_images SET rating=0 WHERE id=$1", first)
        assert "空间" not in (await selection.history(c, sealer, personalize=True)).affinity

        for _ in range(13):
            await sample("关系")
        later = await selection.history(c, sealer, personalize=True, song_id="first")
        assert len(later.recent) == 12 and all(t.center == "关系" for t in later.recent)
        assert [t.center for t in later.same_song] == ["空间"]
        assert "关系" not in later.affinity


def test_same_event_is_detected_when_shot_size_and_subject_change():
    prev = selection.Shot.from_doc(dict(center="图形", scale="平面", motif="斜向条纹", event="路口人潮"))
    doc = dict(_board(), event="路口人潮")
    doc["alternate"]["event"] = "落潮赶海"
    memory = selection.History("", [], {"神情": .4}, [prev])
    result = selection.choose([doc], memory, full=True, casts=[[]])[0]
    assert (result["choice"], result["event"]) == ("2/2", "落潮赶海")
    assert "alternate" not in result
    # 近期仅景别相同，不值得放弃这首歌的第一案。
    prev = selection.Shot.from_doc(dict(center="图形", scale="中景", motif="斜向条纹", event="河边"))
    assert selection.choose([doc], selection.History("", [prev], {}), full=True, casts=[[]])[0]["choice"] == "1/2"


def test_mixed_group_cast_and_song_cast_cannot_be_rewritten_by_alternate():
    from types import SimpleNamespace

    cast = {"imas_cg": ["久川凪"], "vwp": ["花譜"]}
    names = selection.cast_names("mix", None, None, cast)
    assert set(names) == {"久川凪", "花譜"}
    assert "久川颯" in selection.cast_names("imas_cg", None, None, None)
    assert selection.cast_names("song", None, SimpleNamespace(roles_ja=names), None) == names
    doc = _board()
    doc["alternate"]["subject"] += "和花譜"
    memory = selection.History("", [selection.Shot.from_doc(doc)], {})
    output = selection.choose([doc], memory, full=True, casts=[names])[0]
    assert output["summary"] == doc["summary"] and "alternate" not in output


def test_classic_slot_with_rotating_neighbour_does_not_enter_the_lottery():
    a, b = _board(), _board()
    a["form"] = "classic"
    b["alternate"]["event"] = "落潮赶海"
    picked = selection.choose([a, b], None, full=True, casts=[None, []])
    assert [d["summary"] for d in picked] == ["回望", "赶海"]
    assert all("alternate" not in d for d in picked)


def test_malformed_slot_is_still_a_board_error():
    with pytest.raises(ideas.BoardError):
        ideas.parse_batch({"ideas": [None]}, [{"form_options": "cinema"}])


def test_short_alternate_is_expanded_from_its_own_idea_not_first_camera():
    first = _take("等车", full=False)
    other = _take("赶海", "动势", "远景", full=False)
    for k in ("language", "lead", "layout", "focus"):
        del other[k]
    current = selection.History("", [selection.Shot.from_doc(first)], {})
    pick = selection.choose([dict(first, alternate=other)], current, full=False, casts=[["久川凪"]])[0]
    assert pick["choice"] == "2/2" and "赶海" in pick["idea"]
    assert not ideas.visual_direction(pick)
    assert "等车" not in str(pick)


def test_unassigned_song_differs_from_locked_cast_and_scenery():
    who, _ = art._subject_direction("open", "歌手", "", None, None, "auto")
    assert "不创作新角色" in who
    for subject in ("open", "scenery", "imas_cg"):
        result = art.build_segments(subject=subject, style="preset", board=dict(form="place", subject="沿海候车亭"))
        assert ("无指定角色" in result["avoid"]) == (subject == "open")
        assert ("人影" in result["avoid"]) == (subject == "scenery")


def test_story_changes_the_first_choice_without_overriding_repetition():
    doc = dict(_board(), scene_pick="alternate")
    history = selection.History("", [], {}, personalize=True)
    names = ["久川凪"]
    assert selection.choose([_board()], history, full=True, casts=[names])[0]["summary"] == "回望"
    chosen = art.parse_board(json.dumps(doc), style="preset", memory=history, cast_names=names)
    assert chosen["summary"] == "赶海"
    assert chosen["choice"] == "2/2"
    segments = art.build_segments(subject="imas_cg", member_names=names, style="preset", board=chosen)
    prompt = atelier.compose_prompt(segments)
    assert "赶海" in prompt and "回望" not in prompt and "scene_pick" not in prompt

    history.same_song = [selection.Shot.from_doc(doc["alternate"])]
    assert selection.choose([doc], history, full=True, casts=[names])[0]["summary"] == "回望"


@pytest.mark.parametrize("pick,enabled,names", [
    ("alternate", False, ["久川凪"]), ("alternate", True, []),
    ("equal", True, ["久川凪"]), ("first", True, ["久川凪"]), (["alternate"], True, ["久川凪"]),
])
def test_story_vote_is_scoped_and_optional(pick, enabled, names):
    doc = dict(_board(), scene_pick=pick)
    history = selection.History("", [], {}, personalize=enabled)
    result = selection.choose([doc], history, full=True, casts=[names])[0]
    assert result["summary"] == "回望"
    assert "scene_pick" not in result and "alternate" not in result
    doc["alternate"]["subject"] = "没有角色的海滩"
    assert selection.choose([doc], history, full=True, casts=[names])[0]["summary"] == "回望"


def test_story_preference_only_at_the_plan_stage_and_for_personalized_cast():
    memory = selection.History("", [], {}, personalize=True)
    material = dict(art_form="cinema", selection=memory)
    names = ["久川凪"]
    text = art._form_system(material, cast_names=names)
    assert selection.STORY in text
    schema = json.loads(text[text.index('{'):])
    assert "alternate" in schema and "scene_pick" not in schema
    assert selection.STORY not in art._form_system(material, cast_names=names, expanding=True)
    assert selection.STORY not in art._form_system(material)
    assert selection.STORY not in art._form_system(dict(material, art_form="classic"), cast_names=names)
    memory.personalize = False
    assert art._form_system(material, cast_names=names) == art._form_system(dict(art_form="cinema"))


@pytest.mark.parametrize("count", [2, 4])
def test_batch_accepts_legacy_vote_without_requesting_new_self_reviews(count):
    memory = selection.History("", [], {}, personalize=True)
    slot = dict(who="久川凪", deck_hint="", allow_refs=False, form_options="cinema",
                choices=[], cast_names=["久川凪"], style_key="film")
    slots = [slot] * count
    parts = ideas.batch_prompt(slots, [], dict(selection=memory))
    assert selection.STORY in "".join(parts)
    schema = json.loads(parts[-1][parts[-1].index("{"):])
    assert "alternate" in schema["ideas"][0] and "scene_pick" not in schema["ideas"][0]
    full = count <= ideas.DIRECT_BOARD_MAX
    doc = dict(_take("回望", full=full), form="cinema", scene_pick="alternate",
               alternate=_take("赶海", "空间", "远景", full=full))
    rest = [dict(_take("看书", "物件", "特写", full=full), form="cinema")] * (count - 1)
    chosen = ideas.parse_batch({"ideas": [doc, *rest]}, slots, memory=memory)["ideas"]
    assert chosen[0]["focus"] == "赶海" and "回望" not in str(chosen[0])
    assert all("scene_pick" not in d and "alternate" not in d for d in chosen)
    assert all(d["focus"] == "看书" for d in chosen[1:])
    assert ("board" in chosen[0]) == full
    memory.personalize = False
    assert selection.STORY not in "".join(ideas.batch_prompt(slots, [], dict(selection=memory)))

def test_self_vote_for_first_does_not_count_twice_or_block_variety():
    prev = selection.Shot.from_doc(dict(center="神情", scale="特写", motif="闭眼听歌"))
    history = selection.History("", [prev], {}, personalize=True)
    names = [["久川凪"]]
    for pick in ["equal", "first"]:
        shot = selection.choose([dict(_board(), scene_pick=pick)], history, full=True, casts=names)
        assert shot[0]["summary"] == "赶海"


@pytest.mark.parametrize("empty", ["鹿乃", " 鹿乃（鹿乃） ", "鹿乃、花譜"])
def test_short_alternate_with_just_the_cast_cannot_displace_a_scene(empty):
    first = dict(_take("自贩机前", full=False), idea="鹿乃在自贩机前抿一口汽水")
    if "花譜" in empty:
        first["idea"] += "，花譜看着她"
    # 真实退化形状：motif、构图标签都在，真正用来扩写的 idea 却只有演员名。
    other = dict(_take("蹲下系鞋带", "动势", "近景", full=False), idea=empty)
    del other["focus"]
    memory = selection.History("", [selection.Shot.from_doc(first)], {}, personalize=True)
    doc = dict(first, form="snapshot", alternate=other)
    picked = selection.choose([doc], memory, full=False, casts=[["鹿乃", "花譜"]])[0]
    assert picked["choice"] == "1/1" and picked["idea"] == first["idea"]


def test_pending_composition_considers_the_subject_and_layout_not_just_distance():
    first = dict(_board(), center="空间", lead="树荫下的河堤", layout="左下有人，小路向右收窄")
    twin = dict(first, motif="看天", event="山中散步", lead="河堤和小路", layout="树枝向右收窄")
    memory = selection.History("", [], {})

    def selected(other):
        memory.pending = [selection.Shot.from_doc(other)]
        return selection.choose([first], memory, full=True, casts=[["久川凪"]])[0]["summary"]

    assert selected(twin) == "赶海"
    assert selected(dict(twin, lead="昏暗的车厢")) == "回望"
    assert selected(dict(twin, layout="近处一张大脸")) == "回望"
    assert selected(dict(twin, scale="远景")) == "回望"
    assert selected(dict(twin, center="关系")) == "回望"
    assert selected(dict(twin, motif="回望", center="关系", scale="远景")) == "赶海"


@pytest.mark.asyncio(loop_scope="session")
async def test_pending_slots_publish_after_validation_and_leave_on_cancel(pool, clean, settings):
    from types import SimpleNamespace

    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    tickets = {"a": {}, "b": {}, "c": {}}
    data = dict(art_form="cinema", selection=selection.History("", [], {}), draft_slots={"a": 1, "b": 1})

    def batch(items):
        slots = [dict(form_options="cinema", choices=[], style_key="film", cast_names=["久川凪"],
                      allow_refs=False, who="久川凪", deck_hint="")] * 2
        return ideas.parse_batch(dict(ideas=items), slots, memory=data["selection"])

    with pytest.raises(art.BoardError):
        await selection.parse_pending(st, data, tickets, batch, [_board()])
    assert not any(tickets.values())
    await selection.parse_pending(st, data, tickets, batch, [_board(), _take("望月", "动势", "远景")])
    assert tickets["a"]["shots"][0].motif == {"回望"}
    assert tickets["b"]["shots"][0].motif == {"望月"}
    other = dict(art_form="cinema", selection=selection.History("", [], {}), draft_slots={"c": 1})

    async def single():
        def parse(text):
            return art.parse_board(text, style="preset", memory=other["selection"], cast_names=["久川凪"])
        return await selection.parse_pending(st, other, tickets, parse, json.dumps(_board()))

    assert (await single())["summary"] == "赶海"
    tickets.pop("a")
    assert (await single())["summary"] == "回望"
    assert not other["selection"].affinity and not other["selection"].recent

    # 分镜票已交接，下一首歌能看到排队和出图中的版本，失败和取消后不再占位。
    work = await pool.fetchval("INSERT INTO atelier_works(title,author) VALUES ('in flight','song_art') RETURNING id")
    params = {"composition": {"notes": st.sealer.seal(json.dumps(_board()))}}
    v = await pool.fetchval("INSERT INTO atelier_versions(work_id,params,segments) VALUES ($1,$2,'{}') RETURNING id",
                            work, params)
    job = await pool.fetchval("INSERT INTO atelier_jobs(version_id) VALUES ($1) RETURNING id", v)
    for state in ("queued", "running", "failed", "canceled", "done"):
        await pool.execute("UPDATE atelier_jobs SET state=$1 WHERE id=$2", state, job)
        expected = "赶海" if state in ("queued", "running") else "回望"
        assert (await single())["summary"] == expected
    await pool.execute("UPDATE atelier_jobs SET state='running' WHERE id=$1", job)
    await pool.execute("UPDATE atelier_versions SET params=$1 WHERE id=$2", {"composition": {"notes": "bad"}}, v)
    assert (await single())["summary"] == "回望"
    assert not other["selection"].affinity and not other["selection"].recent


@pytest.mark.asyncio(loop_scope="session")
async def test_pending_classic_and_expansion_do_not_read_or_publish():
    for material in (None, {}, {"art_form": "classic", "draft_slots": {"x": 1}}):
        tickets = {"x": {}}
        assert await selection.parse_pending(None, material, tickets, str, "old") == "old"
        assert tickets == {"x": {}}


def _frame(title="起风", *, full=True):
    d = dict(summary=title, event="放学" if title == "起风" else "渡口", basis="间奏的休止",
             scene=f"整片白布翻过堤岸，久川凪忽然回头，{title}。", center="动势", scale="中景")
    if full:
        d.update(subject="久川凪，穿蓝外套", camera="逆光，越肩")
    return d


def test_one_passage_to_the_painter_private_tags_and_preference_for_the_planner_only():
    doc = dict(_frame(), form="cinema", alternate=_frame("退潮"))
    material = {"selection": selection.History("", [], {}, personalize=True)}
    art.forms.material_for(material, {"subject": "imas_cg", "art_form": "cinema"}, None)
    system = ideas.form_system(material, cast_names=["久川凪"])
    assert system.count(ideas.ART_FORMS["cinema"]) == system.count(selection.STORY) == 1
    assert not {"language", "layout", "lead", "focus", "scene_pick", "motif"} & json.loads(system[system.index("{"):]).keys()
    board = art.parse_board(json.dumps(doc), style="preset", memory=material["selection"], cast_names=["久川凪"])
    assert board["choice"] == "1/2"
    segments = art.build_segments(subject="imas_cg", member_names=["久川凪"], board=board, style="preset")
    prompt = atelier.compose_prompt(segments)
    for word in (doc["scene"], "穿蓝外套", doc["camera"], ideas.FIGURE_LIGHT, ideas.ART_FORMS["cinema"]):
        assert prompt.count(word) == 1
    assert all(s not in prompt for s in ("退潮", "1/2", "间奏的休止", "放学", "alternate"))
    stored = ideas.board_notes(board)
    assert stored["motif"] == doc["summary"]
    earlier, later = selection.Shot.from_doc(doc), selection.Shot.from_doc(stored)
    assert earlier == later and earlier.lead == later.lead and earlier.layout == later.layout
    assert selection.choose([doc], selection.History("", [], {}, pending=[later]),
                            full=True, casts=[["久川凪"]])[0]["summary"] == "退潮"


@pytest.mark.parametrize("count", [2, 3, 4, 9])
def test_scene_survives_selection_and_batch_handoff(count):
    names = ["久川凪", "久川颯"]
    full = count <= ideas.DIRECT_BOARD_MAX
    turns = [art.forms.slot(dict(art_form="interpret")) for _ in range(count)]
    material = {}
    art.forms.batch_material(material, turns)
    slots = [dict(form_options=art.forms.options(t, describe=False), who="共用名单久川凪", deck_hint="",
                  cast_names=names, style_key="pencil", choices=[], allow_refs=False) for t in turns]
    prompt = ideas.form_system(material, batch=True) + "\n".join(ideas.batch_prompt(slots, [], material))
    assert prompt.count("共用名单久川凪") == 1
    assert prompt.count("鞋袜") == 1
    assert all(prompt.count(ideas.ART_FORMS[key]) == 1 for key in art.forms.FREE)
    assert ('"camera":' in prompt) == full
    first = dict(_frame(full=full), form="cinema", alternate=_frame("退潮", full=full))
    others = [dict(_frame("等车" + str(i), full=full), form="place", event="车站", scale="远景") for i in range(1, count)]
    memory = selection.History("", [selection.Shot.from_doc(first)], {})
    shots = ideas.parse_batch({"ideas": [first, *others]}, slots, memory=memory)["ideas"]
    shot = shots[0]
    assert shot["choice"] == "2/2" and shot["motif"] == "退潮" and "起风" not in str(shot)
    assert selection.Shot.from_doc(shot).layout == selection.Shot.from_doc(first["alternate"]).layout
    if full:
        assert shot["board"]["scene"] == first["alternate"]["scene"]
        return
    followup = art.forms.expand(material, "cinema", "imas_cg", shot)
    system = ideas.form_system(followup, expanding=True)
    assert set(json.loads(system[system.index("{"):])) == {"subject", "camera"}
    assert "鞋袜" not in system
    assert all(v not in system for v in (ideas.ART_FORMS["cinema"], "alternate", "scene_pick", "近期构图"))
    # 即使模型在第二步重写场面、换造型以外的字段，也不能覆盖第一轮的决定。
    def finish(subject):
        attempt = dict(subject=subject, camera="平视", form="mv", summary="换标题", scene="闹市", focus="摆拍")
        return art.parse_board(json.dumps(attempt), style="preset", cast_names=names,
                               scene=followup["committed_scene"], summary=shot["idea"])
    board = finish("久川凪，穿蓝外套")
    assert board["scene"] == first["alternate"]["scene"] and board["summary"] == "退潮"
    assert "focus" not in board and "form" not in board
    with pytest.raises(ideas.BoardError, match="名单"):
        finish("久川颯，穿蓝外套")


@pytest.mark.parametrize("wrong", [dict(scene="久川凪"), dict(scene="久川颯拎着一袋橘子"), dict(camera=""),
                                   dict(style_key="film"), dict(event=""), dict(subject="久川颯")])
def test_incomplete_recast_or_malformed_alternate_cannot_replace_frame(wrong):
    doc = dict(_frame(), form="cinema", alternate=dict(_frame("退潮"), **wrong))
    memory = selection.History("", [selection.Shot.from_doc(doc)], {})
    board = art.parse_board(json.dumps(doc), style="preset", memory=memory, cast_names=["久川凪", "久川颯"])
    assert board["summary"] == "起风" and board["choice"] == "1/1"


def test_technical_medium_only_enters_the_painting():
    material = dict(art_form="mv")
    kwargs = dict(pool=("film", "pencil"), style_key="pencil", preferred_styles=(), auto_choices=())
    medium = ideas.medium(material, "preset", **kwargs)
    name, technique = ideas.ALL_STYLE_CATALOG["pencil"]
    assert medium == name and technique not in medium
    assert technique in ideas.medium({"art_form": "classic"}, "preset", **kwargs)
    assert all(key in ideas.medium(material, "limited", **kwargs) for key in kwargs["pool"])
    assert art.build_segments(subject="open", style="preset", board=dict(form="mv", style_key="pencil"))["style"] == technique


def test_localized_tags_are_comparable_without_rewriting_the_actual_art():
    frame = dict(_frame("空間の奥"), center="空間", scale="遠景", form="place")
    out = selection.choose([frame], None, full=True, casts=[[]])[0]
    assert (out["center"], out["scale"], out["choice"]) == ("空间", "远景", "1/1")
    assert selection.Shot.from_doc(out) == selection.Shot.from_doc(frame)
    assert out["scene"] == frame["scene"] and frame["center"] == "空間"
    assert ideas.recent_board_cues(dict(form="cinema", scene="她们靠肩坐在一起")) == "［已用：近距贴贴］"


def test_scenery_board_does_not_invite_costumes_or_human_poses():
    for batch in (False, True):
        system = ideas.form_system(dict(art_form="place", scenery=True, allow_refs=False), batch=batch)
        assert ideas.ART_FORMS["place"] in system
        assert "鞋袜" not in system and "回望" not in system and "立绘" not in system


@pytest.mark.asyncio(loop_scope="session")
async def test_old_long_directions_are_local_evidence_never_creative_material(settings):
    from datetime import datetime, timezone

    sealer = Sealer(settings.seal_key.get_secret_value())
    raw = "播放器背景，横幅 16:10。" + "原来的文字和构图。" * 12 + "铁架下仰望升月。"
    rows = [
        {"song_art_idea": sealer.seal(raw)},
        {"prompt": sealer.seal("空房间的沙发")},
        {"segments": sealer.seal(json.dumps({"scene": "旧车站的雨棚", "light": "不要改动光线"}))},
        {"board": sealer.seal(json.dumps({"summary": "云上", "camera": "横屏", "scene": "整段旧分镜"}))},
    ]

    class Source:
        async def fetch(self, *_args):
            return [dict({"created_at": datetime.now(timezone.utc), "song_art_idea": "", "board": "", "segments": ""},
                         **row) for row in rows]

    memory = selection.History("", [], {})
    own = await ideas.song_history(Source(), sealer, "test", [(1, "准备中"), (2, "准备中")], memory=memory)
    assert own == ["云上", "准备中"]
    prompt = "\n".join(ideas.history_parts("这首歌", own, ["《这首歌》云上", "《另一首》喂海鸥"]))
    assert prompt.count("云上") == 1 and "喂海鸥" in prompt
    assert all(word not in prompt for word in ("铁架", "播放器", "沙发", "雨棚", "横屏", "整段旧分镜"))
    for motif in ("铁架下仰望升月", "空房间的沙发", "旧车站的雨棚"):
        doc = dict(_frame(motif), form="cinema", alternate=_frame("倒出贝壳"))
        picked = selection.choose([doc], memory, full=True, casts=[["久川凪"]])[0]
        assert picked["summary"] == "倒出贝壳"


@pytest.mark.parametrize("count", [1, 2, 4])
def test_acting_informs_one_choice_and_never_gets_painted_as_text(count):
    from hakoniwa import music_cast_catalog as cast

    people = ["柚鳥ナツ", "杏山カズサ"]
    material = dict(art_form="place", selection=selection.History("", [], {}, personalize=True))
    who, _ = art._subject_direction("ba_sweets", "", "", None, people, "all")
    if count == 1:
        plan = ideas.form_system(material, cast_names=people) + who
    else:
        slot = dict(who=who, deck_hint="", allow_refs=False, form_options="place",
                    choices=[], cast_names=people, style_key="film")
        plan = ideas.form_system(material, batch=True) + "".join(ideas.batch_prompt([slot] * count, [], material))
    assert plan.count(cast.acting_notes(people)) == 1 and "主角来自" not in plan
    assert "画齐这 2 位成员" in plan and "南宫羽" not in plan
    sealed = ideas.form_system(dict(material, committed_scene="桥上两人隔着一段路"), cast_names=people)
    board = dict(form="place", scene="桥上两人隔着一段路", subject="柚鳥ナツ拎着纸袋，杏山カズサ靠着栏杆")
    painted = art.build_segments(subject="ba_sweets", style="preset", board=board, member_names=people)
    assert board["scene"] in painted["scene"] and ideas.ART_FORMS["place"] in painted["scene"]
    for name in people:
        assert name in painted["subject"]
        assert cast._ACTING[name] not in sealed + "".join(painted.values())
    for mode in ("scenery", "open_subject"):
        empty = ideas.form_system(dict(material, **{mode: True}))
        assert "柚鳥ナツ" not in empty and "性格" not in empty


def test_lyric_form_in_fixed_interpret_and_rotation_avoids_inventing_lyrics():
    from hakoniwa import music_art_forms as forms

    assert forms.NAMES["lyric"] == "歌词一幕" and "lyric" in forms.FREE
    prefs = dict(subject="scenery", art_form="classic")
    forms.resolve(prefs, dict(art_form="lyric"))
    material = dict(lyrics_hidden=True, scenery=True)
    forms.material_for(material, prefs, None)
    text = ideas.form_system(material)
    assert "不虚构歌词" in text and "性格" not in text
    seg = art.build_segments(subject="scenery", style="preset", board=dict(form="lyric", scene="最后一盏灯熄灭"))
    assert "最后一盏灯" in seg["scene"] and "歌词一幕" in seg["scene"]
    cfg = forms.normalize(dict(enabled=True, pool=["place", "lyric"], stars=[]))
    assert set(forms.order(cfg, [], "", 2)) == {"place", "lyric"}


def test_chinatsu_wears_casual_clothes_without_changing_teammates_or_anchors():
    from hakoniwa import music_art_presets as presets, music_art_story as story, music_cast_catalog as cast

    group = cast.CAST_CATALOG["zzz_aod"]
    names = list(dict(group.subunits)["妄想天使"])
    rules = cast.cast_outfit_rules(names)
    assert "私服" in rules and all(name in rules for name in names)
    assert all(cast.ROLE_OUTFIT_RULES[n] in cast.band_who_text(group, names=names) for n in names)
    assert "背后小巧白色天使羽翼" not in cast.band_look(group, group.members)
    assert "腰间小巧白色羽翼" not in cast.band_look(group, group.members)
    assert not cast.cast_outfit_rules(["席德"])
    for key, crop in [("original", None), ("auto", "head")]:
        _, options = presets.resolve_ref_execution("auto", outfit_key=key, board_subject="应季私服", has_refs=True)
        assert options.get("ref_crop") == crop
    inputs = dict(title="试曲", artist="", material=dict(duration_ms=60000),
                  cast_spec=[dict(name=n, work=group.ja, look="") for n in names],
                  narrative_mode="film", dialogue_mode="silent", style_key="film", scene_count=3,
                  orientation="landscape")
    first = story._build_director_prompt(**inputs)
    assert cast.acting_notes(names) in first and rules in first
    assert rules not in story._build_director_prompt(**inputs, parent_bible={"outfit_lock": "蓝色外套"})
    assert rules not in story._build_director_prompt(**inputs, has_existing_anchor=True)


@pytest.mark.asyncio(loop_scope="session")
async def test_machine_dislikes_cannot_ban_long_shots_or_erase_user_notes(monkeypatch):
    from hakoniwa import music_art_taste as taste

    async def empty(_):
        return ""

    monkeypatch.setattr(taste, "recent_feedback_guard", empty)
    summary = "近期避雷：肢体错位；人物被大场景吞没、脸部过小；强光长影抢戏。"
    dna = dict(enabled=True, source="vision", summary=summary, user_note="保留我的景别选择")
    prompt = await taste.build_taste_prompt(None, dna=dna)
    assert "脸部过小" not in prompt and "强光长影" in prompt and "肢体错位" in prompt
    assert dna["user_note"] in prompt and dna["summary"] == summary
    assert summary in await taste.build_taste_prompt(None, dna=dict(dna, source="manual"))


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("count", [1, 2])
async def test_rotation_mismatch_can_be_repaired_before_any_job_is_started(monkeypatch, count):
    from types import SimpleNamespace

    turns = [dict(key="place", strategy="rotate", pool=["place", "lyric"])] * count
    material = {}
    if count > 1:
        art.forms.batch_material(material, turns)
    else:
        prefs = dict(subject="scenery", form_plan=dict(config=dict(pool=turns[0]["pool"]), keys=["place"], ids=["a"]))
        art.forms.material_for(material, prefs, None)
    attempts = []

    class Movie:
        def __init__(self, *args, **kwargs):
            pass

        async def chat(self, model, system, messages, *args, **kwargs):
            attempts.append(messages[-1]["content"])
            answer = dict(form="lyric" if len(attempts) == 1 else "place")
            raw = json.dumps(dict(ideas=[answer] * count) if count > 1 else answer)
            return SimpleNamespace(tool_calls=[], text=raw, raw_assistant=dict(role="assistant", content=raw))

        async def aclose(self):
            pass

    monkeypatch.setattr(art, "LLM", Movie)
    cfg = SimpleNamespace(ready=True, song_art_model=lambda: "test")
    result = await art._ask_board_json(None, cfg, "", [], song_id="s", title="", artist="", album="",
                                       transport=None, interactive=False, enable_tools=True, label="分镜",
                                       parse=json.loads, material=material)
    assert len(attempts) == 2 and "place" in attempts[1] and "skip" in attempts[1]
    assert all(r["form"] == "place" for r in result.get("ideas", [result]))
    allowed = dict(form="lyric", skip="歌词里的决定先于场景变化")
    assert art.forms.finish(turns[0], allowed, "s")["form"] == "lyric"
    with pytest.raises(art.BoardError):
        art.forms.finish(turns[0], dict(allowed, form="classic"), "s")

@pytest.mark.parametrize("alias", ["妄想天使", "妄想エンジェル", "Angels of Delusion"])
def test_angels_only_cast_chinatsu_while_seed_is_independently_available(alias):
    from hakoniwa import music_cast_catalog as cast

    assert cast.library_cast(alias, "绝区零").roles_ja == ("千夏",)
    assert cast.normalize_cast([alias], strict=True) == {"zzz_aod": ["千夏"]}
    assert cast.library_cast("席德", "绝区零").roles_ja == ("席德",)
    group = next(u for g in cast.cast_catalog() for u in g["units"] if u["key"] == "zzz_aod")
    assert [m["name"] for m in group["members"]] == ["千夏", "席德"]
    assert group["subunits"] == [dict(label="妄想天使", members=["千夏"])]


def test_removed_members_do_not_reenter_draws_through_prefs_ideas_or_refs():
    from hakoniwa import music_cast_catalog as cast

    old = {"zzz_aod": ["爱芮", "千夏", "南宫羽"]}
    assert cast.normalize_cast(old) == {"zzz_aod": ["千夏"]}
    assert cast.normalize_favorites(old["zzz_aod"]) == ["千夏"]
    for name in ("爱芮", "南宫羽", "アリア", "Nangong Yu"):
        assert cast.resolve_cast_name(name) is None
        assert not cast.role_official_url("ゼンレスゾーンゼロ", name)
        assert not cast.normalize_cast({"zzz_aod": [name]})
        for check in (cast.normalize_draw_cast, cast.normalize_idea_cast):
            with pytest.raises(ValueError):
                check({"zzz_aod": [name]})


@pytest.mark.parametrize("idea", [False, True])
def test_reprise_keeps_available_roles_without_mutating_the_original_or_drawing_a_random_replacement(idea):
    from hakoniwa import music_art_forms as forms

    names = ["千夏", "南宫羽"]
    cast = {"zzz_aod": names}
    saved = dict(subject="cast", cast=cast, castCount="all")
    params = {"idea_cast": cast} if idea else {"composition": {"reprise": saved}}
    for raw in (params, json.dumps(params)):
        retry = forms.image_context(raw, "zzz_aod-preset.film")
        assert retry["cast"] == {"zzz_aod": ["千夏"]}
        assert retry["subject"] == ("mix" if idea else "cast")
    assert names == ["千夏", "南宫羽"]
    names.remove("千夏")
    assert forms.image_context(params, "zzz_aod-preset.film") == {"unavailable": True}
