"""Names without a fixed translation are found in the recognised text, so the user can settle them once."""

from studio import glossary

from conftest import cue


def lines(*texts):
    return [{**cue(index * 1000, index * 1000 + 900, text), "id": f"c{index}"} for index, text in enumerate(texts)]


def test_unknown_katakana_words_are_suggested_and_everyday_ones_are_not():
    found = glossary.candidates(lines("トレーナーさんとフルールドシュマンちゃん", "フルールドシュマンは強い", "ランダムボイスのカメラ"), [])
    assert [(item["word"], item["count"], item["cues"]) for item in found] == [("フルールドシュマン", 2, ["c0", "c1"])]


def test_a_name_that_differs_by_a_sound_is_pointed_at_the_more_frequent_spelling():
    found = {item["word"]: item for item in glossary.candidates(lines("フルールドシュマンちゃん", "フルールドシュマンは強い", "ウールドシュマンちゃん"), [])}
    assert found["ウールドシュマン"]["like"] == "フルールドシュマン" and found["フルールドシュマン"]["like"] == ""


def test_a_word_with_a_fixed_translation_is_no_longer_suggested_but_its_mishearings_are():
    terms = [{"id": "1", "source": "フルールドシュマン", "target": "芙蕾尔德舍曼", "note": "", "kind": "term"}]
    found = glossary.candidates(lines("フルールドシュマンちゃん", "ウールドシュマンちゃん"), terms)
    assert [(item["word"], item["like"]) for item in found] == [("ウールドシュマン", "フルールドシュマン")]
    fixed = terms + [{"id": "2", "source": "ウールドシュマン", "target": "フルールドシュマン", "note": "", "kind": "asr_fix"}]
    assert glossary.candidates(lines("フルールドシュマンちゃん", "ウールドシュマンちゃん"), fixed) == []


def test_katakana_that_always_carries_the_same_kanji_is_one_word():
    found = glossary.candidates(lines("かわいいモブウマ娘", "モブウマ娘が走る"), [])
    assert [item["word"] for item in found] == ["モブウマ娘"]
