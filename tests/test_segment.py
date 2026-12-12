"""Cue times come from the sound, not from the recogniser's loose word times.

The waveform here is synthetic (quiet background, loud where a voice "speaks"), so the true start and end of every
sentence are known exactly.
"""

import numpy as np

from studio import segment


def waveform(spans, total_ms=9000, seed=7):
    rng = np.random.default_rng(seed)
    peaks = rng.integers(0, 3, total_ms // 10).astype(np.uint8)
    for start, end in spans:
        peaks[start // 10:end // 10] = rng.integers(60, 120, (end - start) // 10)
    return peaks


def word(start, end, text, probability=0.9):
    return {"s": start, "e": end, "w": text, "p": probability}


SPOKEN = [(1000, 2500), (3200, 4600), (6000, 7000)]
# what a recogniser typically reports: starts early, ends early, silence counted into the next sentence
LOOSE = [{"start": 700, "end": 2300, "text": "おはようございます。", "words": []},
         {"start": 2400, "end": 4400, "text": "今日もいい天気ですね。", "words": []},
         {"start": 5800, "end": 6900, "text": "はい。", "words": []}]


def test_each_sentence_is_placed_on_its_voice():
    cues = segment.build_cues(LOOSE, peaks=waveform(SPOKEN))
    assert [(cue["start"], cue["end"]) for cue in cues] == SPOKEN
    assert [cue["source"] for cue in cues] == ["おはようございます。", "今日もいい天気ですね。", "はい。"]
    assert all(cue["source_by"] == "asr" for cue in cues)


def test_a_pause_inside_one_recognised_segment_cuts_it_at_the_sentence_boundary():
    words = [word(700, 1300, "おはよう"), word(1300, 2300, "ございます。"), word(2300, 3500, "今日も"), word(3500, 4000, "いい"), word(4000, 4400, "天気ですね。")]
    merged = [{"start": 700, "end": 4400, "text": "おはようございます。今日もいい天気ですね。", "words": words}]
    cues = segment.build_cues(merged, peaks=waveform(SPOKEN[:2]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 2500, "おはようございます。"), (3200, 4600, "今日もいい天気ですね。")]


def test_without_a_waveform_the_word_times_decide():
    words = [word(700, 1300, "おはよう"), word(1300, 2300, "ございます。"), word(2300, 3500, "今日も"), word(3500, 4400, "いい天気ですね。")]
    cues = segment.build_cues([{"start": 700, "end": 4400, "text": "", "words": words}])
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(700, 2300, "おはようございます。"), (2300, 4400, "今日もいい天気ですね。")]


def test_where_the_sound_cannot_tell_voice_from_background_the_recognised_times_are_kept():
    noise = np.random.default_rng(1).integers(40, 60, 900).astype(np.uint8)
    cues = segment.build_cues(LOOSE[:2], peaks=noise)
    assert [(cue["start"], cue["end"]) for cue in cues] == [(700, 2300), (2400, 4400)]


def test_recognition_quality_travels_with_the_cue():
    segments = [{"start": 900, "end": 2400, "text": "", "logprob": -0.31, "no_speech": 0.02, "ratio": 1.1,
                 "words": [word(900, 1500, "おはよう", 0.5), word(1500, 2400, "ございます。", 0.9)]}]
    cue = segment.build_cues(segments, peaks=waveform(SPOKEN))[0]
    assert cue["asr"] == {"logprob": -0.31, "no_speech": 0.02, "ratio": 1.1, "prob": 0.7}


def test_recognition_fixes_from_the_glossary_are_applied():
    terms = [{"id": "1", "source": "アルダム", "target": "アルダン", "note": "", "kind": "asr_fix"}]
    cues = segment.build_cues([{"start": 900, "end": 2400, "text": "おはよう、アルダム。", "words": []}], peaks=waveform(SPOKEN), terms=terms)
    assert cues[0]["source"] == "おはよう、アルダン。"


def test_a_long_sentence_is_cut_at_a_comma_not_in_the_middle_of_a_word():
    text = "明日の午後は図書館で勉強してから、みんなで一緒に新しくできた駅前の店へ晩ご飯を食べに行こうと思っています。"
    cues = segment.build_cues([{"start": 1000, "end": 8000, "text": text, "words": []}], peaks=waveform([(1000, 8000)]))
    assert len(cues) >= 2 and "".join(cue["source"] for cue in cues) == text
    assert cues[0]["source"].endswith("、")
    assert all(left["end"] <= right["start"] for left, right in zip(cues, cues[1:]))


def test_settle_adds_reading_room_without_overlapping_neighbours():
    cues = segment.settle([{"start": 1000, "end": 2500}, {"start": 2560, "end": 2900}, {"start": 6000, "end": 6200}], ceiling=9000)
    assert cues[0]["start"] == 1000 - segment.LEAD_IN
    assert all(left["end"] + segment.MIN_GAP <= right["start"] for left, right in zip(cues, cues[1:]))
    assert cues[2]["end"] - cues[2]["start"] >= segment.MIN_SHOW            # a short "はい" stays up long enough to read
    assert cues[1]["end"] >= 2900                                           # never shorter than the speech itself


def test_settle_respects_the_cues_around_a_re_recognised_stretch():
    cues = segment.settle([{"start": 5000, "end": 5200}], floor=4990, ceiling=5600)
    assert cues[0]["start"] >= 4990 and cues[0]["end"] <= 5600


def test_japanese_phrase_starts_are_never_inside_a_word():
    text = "図書館で勉強してから晩ご飯を食べに行こう"
    starts = segment._japanese_starts(text)
    inside_words = {1, 2, 5, 11, 12, 15, 18}          # 図|書|館, 勉|強, 晩|ご|飯, 食|べ, 行|こ|う
    assert starts and not starts & inside_words
    assert {text.index("晩ご飯"), text.index("食べ")} <= starts
    assert segment._japanese_starts("おはようございます、トレーナーさん。") == {10}


def test_a_space_left_by_the_recogniser_separates_two_speakers():
    """Whisper sometimes writes no punctuation; between two sentences it then leaves a space."""
    merged = [{"start": 800, "end": 4600, "text": "私も一緒に行ってもいいですか ダイヤも来るのかい", "words": []}]
    cues = segment.build_cues(merged, peaks=waveform([(1000, 3000), (3500, 4700)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 3000, "私も一緒に行ってもいいですか"), (3500, 4700, "ダイヤも来るのかい")]


def test_a_space_inside_a_foreign_name_is_not_a_sentence_break():
    assert 2 not in segment.boundaries("Apple Watch を買った", [], "ja").values()


def test_a_few_characters_after_a_short_pause_do_not_become_their_own_cue():
    halting = [{"start": 800, "end": 4000, "text": "今日も いい天気ですね", "words": []}]
    cues = segment.build_cues(halting, peaks=waveform([(1000, 1700), (2160, 3500)]))
    assert [(cue["start"], cue["end"]) for cue in cues] == [(1000, 3500)]


def test_a_short_reply_after_a_real_stop_stays_its_own_cue():
    reply = [{"start": 800, "end": 5200, "text": "今日もいい天気ですね。はい。", "words": []}]
    cues = segment.build_cues(reply, peaks=waveform([(1000, 3000), (4300, 4800)]))
    assert [(cue["start"], cue["end"], cue["source"]) for cue in cues] == [(1000, 3000, "今日もいい天気ですね。"), (4300, 4800, "はい。")]
