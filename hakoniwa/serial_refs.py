"""Read-only ordinal evidence shared by status and main-chat concern selection."""
import re

_DIGITS = str.maketrans("〇零一二三四五六七八九两", "001234567892")
_COMPONENT = re.compile(r"第\s*(\d{1,4}|[1-9]?十\d?)\s*([季集話话])")
SEASON_EPISODE = re.compile(r"(?i)s(\d{1,3})e(\d{1,4})(?!\d)")


def serial_refs(text: str) -> dict[str, set[str]]:
    """A conflicting ordinal can rule out a broad match, never prove an identity."""
    refs = {"季": set(), "集": set()}
    text = text.translate(_DIGITS)
    # Compare only unambiguous decimal or tens forms. Never treat 二十 as the literal "2十".
    for value, unit in _COMPONENT.findall(text):
        if "十" in value:
            tens, ones = value.split("十")
            value = (tens or "1") + (ones or "0")
        refs["季" if unit == "季" else "集"].add(str(int(value)))
    for season, episode in SEASON_EPISODE.findall(text):
        refs["季"].add(str(int(season)))
        refs["集"].add(str(int(episode)))
    return refs


def serial_groups(text: str) -> list[dict[str, set[str]]]:
    """Keep separately stated season/episode pairs together; never infer missing episodes."""
    refs = serial_refs(text)
    if len(refs["季"]) < 2 or len(refs["集"]) < 2:
        return [refs]
    normalized = text.translate(_DIGITS)
    starts = [m.start() for m in _COMPONENT.finditer(normalized) if m[2] == "季"]
    starts.extend(m.start() for m in SEASON_EPISODE.finditer(normalized))
    starts.sort()
    groups = [serial_refs(text[a:b]) for a, b in zip(starts, starts[1:] + [len(text)])]
    return groups if all(g["集"] for g in groups) and not serial_refs(text[:starts[0]])["集"] else [refs]
