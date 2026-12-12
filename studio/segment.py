"""Turns recognised speech (segments with word times) into subtitle cues with times a viewer would agree with.

Whisper's text is good but its word times are loose in a systematic way: the silence before a sentence is counted
into its first word, the last word is cut short, and near pauses single words drift by up to a second. The
recording itself knows better, so: the text comes from the recogniser, the times come from the waveform, and a cue
is only ever cut at a word or phrase boundary.

1. `Sound` marks, per 10 ms, whether a voice stands out from the local background (and where it cannot tell).
   Loudness cannot tell a voice from music, so the voice detector's map of where somebody speaks limits it.
2. Each recognised segment is placed on its voice (`snap`): start at the onset, end where the voice stops. A last
   syllable after a swallowed sound (…です_か) still ends the sentence; a short word the recogniser wrote into the
   pause before it is said moves to its voice.
3. Inside a segment the real pauses are found; the text is cut at the phrase boundary that matches each pause
   (speech is roughly even, so the share of voiced time before a pause tells how much of the text precedes it).
4. Long runs are cut at commas, or where a clause ends when the recogniser wrote no punctuation; `settle` adds a
   short lead-in/out and a minimum display time in the free room.

Where the sound gives no clear answer (loud music, noise), the recogniser's own times are used.
"""

from __future__ import annotations

import functools

import numpy as np

from . import glossary

SENTENCE_END = "。！？!?…"
SOFT_BREAK = "、，,；;"
PUNCTUATION = SENTENCE_END + SOFT_BREAK + " 　「」『』（）()・"
MAX_DURATION = 7000
MAX_MASS = 36              # characters (not counting punctuation) a cue may hold before it is cut
MIN_MASS = 4               # fewer characters than this do not stand as a cue of their own after a short pause
STEP = 10                  # ms per waveform value
PAUSE = 40                 # frames of quiet that can separate two cues (400 ms)
LONG_PAUSE = 100           # frames of quiet that always do (1 s)
BARE_PAUSE = 60            # frames of quiet that cut text the recogniser left without punctuation
QUIET_END = 20             # frames of quiet that end a phrase (shorter dips are consonants)
LATE_GAP, LATE_LENGTH = 30, 30         # a last sound this soon after the voice stopped, and no longer than this, may still be part of it
CLAUSE_END, TORN = 0.8, -0.8           # how much a clause end attracts a cut and a torn phrase repels it (1 = as much as a comma)
SPEECH_LEAD, SPEECH_TRAIL = 20, 50     # frames before what the voice detector heard that count as the voice / after it in which it may fade out
SPEECH_QUIET, SPEECH_SLACK = 5, 10     # frames of quiet that end the fade; frames granted when the sound never goes quiet
LEAD_IN, LEAD_OUT, MIN_GAP, MIN_SHOW = 60, 160, 40, 700


class Sound:
    """Voice activity from waveform peaks, with a threshold that follows the local background.

    Loudness alone cannot tell a voice from music. `speech` is where a voice detector heard somebody ([[start, end]]
    in ms, roughly): outside it nothing counts as a voice, inside it the waveform says exactly where the voice
    starts and stops."""

    def __init__(self, peaks, speech: list[list[int]] | None = None) -> None:
        self.level = np.asarray(peaks, dtype=np.float32)
        self.total = len(self.level)
        self.active = np.zeros(self.total, dtype=bool)
        self.clear = np.zeros(self.total, dtype=bool)        # True where voice and background are clearly apart
        block, reach = 200, 600                              # decide every 2 s from the surrounding 12 s
        for start in range(0, self.total, block):
            window = self.level[max(0, start - reach):min(self.total, start + block + reach)]
            background, voice = float(np.percentile(window, 5)), float(np.percentile(window, 95))
            if voice >= max(6.0, background * 2.5 + 2):
                threshold = max(2.0, background + 0.12 * (voice - background))
                self.active[start:start + block] = self.level[start:start + block] > threshold
                self.clear[start:start + block] = True
        self.heard = None
        if speech:
            self.heard = np.zeros(self.total, dtype=bool)
            for left, right in speech:
                # a soft first syllable is easily missed, and a subtitle that comes a moment early does no harm
                self.heard[max(0, left // STEP - SPEECH_LEAD):self._fade(min(self.total, right // STEP))] = True
            self.active &= self.heard

    def _fade(self, edge: int) -> int:
        """Where the voice that the detector heard up to `edge` really stops.

        The detector loses a voice that fades out up to half a second early. If the sound goes quiet within
        SPEECH_TRAIL frames, the voice lasted until then; if it plays on, it is music or noise and the detector's
        edge stands."""
        quiet = 0
        for position in range(edge, min(self.total, edge + SPEECH_TRAIL + SPEECH_QUIET)):
            quiet = quiet + 1 if not self.active[position] else 0
            if quiet >= SPEECH_QUIET:
                return position - (SPEECH_QUIET - 1)
        if edge + SPEECH_TRAIL + SPEECH_QUIET > self.total:
            return self.total                    # the recording ends before the sound does
        return edge + SPEECH_SLACK

    def next_heard(self, position: int, limit: int) -> int:
        """The first frame from `position` on where the voice detector heard somebody (`position` if it heard nobody before `limit`)."""
        limit = min(limit, self.total)
        if self.heard is None or position < 0 or position >= limit or self.heard[position]:
            return position
        ahead = np.flatnonzero(self.heard[position:limit])
        return position + int(ahead[0]) if len(ahead) else position

    def reliable(self, first: int, last: int) -> bool:
        first, last = max(0, first), min(self.total, last)
        return last > first and bool(self.clear[first:last].all())

    def quiet_runs(self, first: int, last: int, minimum: int) -> list[tuple[int, int]]:
        """Stretches of at least `minimum` quiet frames inside [first, last)."""
        runs, start = [], None
        for position in range(max(0, first), min(self.total, last)):
            if not self.active[position]:
                start = position if start is None else start
            elif start is not None:
                if position - start >= minimum:
                    runs.append((start, position))
                start = None
        if start is not None and min(self.total, last) - start >= minimum:
            runs.append((start, min(self.total, last)))
        return runs

    def islands(self, first: int, last: int) -> list[tuple[int, int]]:
        """The voiced stretches of [first, last), separated by pauses of at least PAUSE frames."""
        result, cursor = [], first
        for quiet_start, quiet_end in self.quiet_runs(first, last, PAUSE):
            if quiet_start > cursor:
                result.append((cursor, quiet_start))
            cursor = quiet_end
        if last > cursor:
            result.append((cursor, last))
        return result

    def next_onset(self, position: int, limit: int) -> int | None:
        streak = 0
        for cursor in range(max(0, position), min(self.total, limit)):
            streak = streak + 1 if self.active[cursor] else 0
            if streak >= 3:
                return cursor - 2
        return None

    def voice_end(self, position: int, limit: int) -> int | None:
        """First frame of the quiet that ends the voice running at `position`; None if it runs on to `limit`."""
        streak = 0
        for cursor in range(max(0, position), min(self.total, limit)):
            streak = streak + 1 if not self.active[cursor] else 0
            if streak >= QUIET_END:
                return cursor - QUIET_END + 1
        return None

    def late_syllable(self, end: int, limit: int) -> int:
        """The end of the voice that seemed to stop at `end`, counting a last short sound that belongs to it.

        Japanese swallows the す of です and ます: "…ですか" is heard as "…de", a gap of a fifth of a second, "ka". That
        last sound belongs to the sentence when it comes soon, is short, and the silence after it is clearly longer
        than the gap before it."""
        onset = self.next_onset(end, min(limit, end + LATE_GAP))
        if onset is None:
            return end
        stop = self.voice_end(onset, min(self.total, onset + LATE_LENGTH + QUIET_END))
        if stop is None or stop > limit:
            return end
        quiet_needed = max(QUIET_END, (onset - end) * 3 // 2)
        return stop if self.next_onset(stop, min(self.total, stop + quiet_needed)) is None else end

    def last_sound(self, position: int, limit: int) -> int | None:
        for cursor in range(min(self.total - 1, position), max(0, limit) - 1, -1):
            if self.active[cursor] and cursor > 0 and self.active[cursor - 1]:
                return cursor
        return None

    def voice_start(self, position: int, limit: int) -> int:
        """Walk back from a frame inside a voice to where that voice began (not past `limit`)."""
        streak = 0
        for cursor in range(min(self.total - 1, position), max(0, limit) - 1, -1):
            streak = streak + 1 if not self.active[cursor] else 0
            if streak >= 8:
                return cursor + 8
        return max(0, limit)

    def softest(self, around: int, reach: int = 15) -> int:
        """The quietest frame near `around`: the best place to change subtitles inside running speech."""
        first, last = max(0, around - reach), min(self.total, around + reach + 1)
        if last - first < 3:
            return around
        smooth = np.convolve(self.level[first:last], np.ones(3) / 3, mode="same")
        return first + int(np.argmin(smooth))


# --------------------------------------------------------------------------- where a text may be cut

_tokenizer = None


def tokenizer():
    """The Japanese word splitter, made on first use (raises when it is not installed)."""
    global _tokenizer
    if _tokenizer is None:
        from janome.tokenizer import Tokenizer
        _tokenizer = Tokenizer()
    return _tokenizer


@functools.lru_cache(maxsize=2048)
def _phrases(text: str) -> tuple[frozenset[int], tuple[tuple[int, float], ...]]:
    """The phrase (bunsetsu) starts of a Japanese text, and how good each is as a place to change subtitles:
    above 0 right after a clause (…けど, …から, …よね), below 0 where the cut would tear a word from the verb or
    noun it belongs to (…を, …の)."""
    try:
        starts, lean, position, previous = set(), {}, 0, None
        for token in tokenizer().tokenize(text):
            major, minor = (token.part_of_speech.split(",") + ["*"])[:2]
            attached = major in ("助詞", "助動詞", "記号") or minor in ("接尾", "非自立")
            compound = previous is not None and ((previous[0] == "名詞" and major == "名詞" and previous[1] != "接尾") or previous[0] == "接頭詞")
            if position and not attached and not compound:
                starts.add(position)
                if previous[0] == "助詞" and previous[1] in ("接続助詞", "終助詞"):
                    lean[position] = CLAUSE_END / 2 if previous[2] == "と" else CLAUSE_END       # と is as often "that" as "when"
                elif previous[0] == "助詞" and previous[2] in ("を", "の") and previous[1] in ("格助詞", "連体化"):
                    lean[position] = TORN
            previous = (major, minor, token.surface)
            position += len(token.surface)
        return frozenset(starts), tuple(lean.items())
    except Exception:  # noqa: BLE001 - without the tokenizer, cuts fall back to punctuation only
        return frozenset(), ()


def _japanese_starts(text: str) -> set[int]:
    """Character offsets where a new phrase starts, so a cut never lands inside a word."""
    return set(_phrases(text)[0])


def leanings(text: str, language: str) -> dict[int, float]:
    """offset -> preference for cutting there, for the places grammar has an opinion about (see `_phrases`)."""
    return dict(_phrases(text)[1]) if language in ("ja", "zh", "yue") else {}


def boundaries(text: str, words: list[dict], language: str) -> dict[int, int]:
    """offset -> strength for every place the text may be cut: 2 after a sentence end, 1 after a comma, 0 at a phrase start."""
    allowed: dict[int, int] = {}
    if language in ("ja", "zh", "yue"):
        allowed.update({offset: 0 for offset in _japanese_starts(text)})
    else:
        offset = 0
        for word in words:
            if offset and word["w"][:1] == " ":
                allowed[offset + 1] = 0
            offset += len(word["w"])
    for index, char in enumerate(text[:-1]):
        following = index + 1
        while following < len(text) and text[following] in PUNCTUATION:      # closing marks stay with the sentence they end
            following += 1
        if following < len(text):
            if char in SENTENCE_END:
                allowed[following] = 2
            elif char in SOFT_BREAK:
                allowed[following] = max(1, allowed.get(following, 0))
            elif char in " 　" and index and ord(text[index - 1]) > 0x2E7F and ord(text[following]) > 0x2E7F:
                allowed[following] = 2          # between Japanese words a space is where the recogniser left out a full stop
    return {offset: strength for offset, strength in allowed.items() if 0 < offset < len(text)}


def _mass(text: str) -> np.ndarray:
    """Cumulative count of spoken characters: mass[i] = how many of text[:i] take time to say."""
    return np.concatenate([[0], np.cumsum([0 if char in PUNCTUATION else 1 for char in text])])


def _time_at(fraction: float, islands: list[tuple[int, int]]) -> int:
    """The frame at which `fraction` of the voiced time in these islands has passed."""
    total = sum(end - start for start, end in islands)
    wanted = fraction * total
    for start, end in islands:
        if wanted <= end - start:
            return int(start + wanted)
        wanted -= end - start
    return islands[-1][1]


def _cut_by_sound(text: str, words: list[dict], first: int, last: int, sound: Sound, language: str) -> list[dict]:
    """Pieces {start, end, text} of one recognised segment whose voice runs over frames [first, last)."""
    islands = sound.islands(first, last) or [(first, last)]
    allowed, lean, mass = boundaries(text, words, language), leanings(text, language), _mass(text)
    total_mass, total_voiced = int(mass[-1]), sum(end - start for start, end in islands)
    punctuated = any(strength for strength in allowed.values())
    cuts: list[tuple[int, int]] = []           # (text offset, index of the first island after the cut)
    floor_offset, voiced = 0, 0
    for index in range(len(islands) - 1):
        voiced += islands[index][1] - islands[index][0]
        target = voiced / total_voiced * total_mass
        candidates = [offset for offset in allowed if offset > floor_offset and 0 < mass[offset] < total_mass]
        if not candidates:
            break
        best = min(candidates, key=lambda offset: abs(mass[offset] - target) - 1.5 * (allowed[offset] + lean.get(offset, 0.0)))
        if abs(mass[best] - target) > max(4.0, 0.3 * total_mass):
            continue                             # nothing in the text matches this pause: leave it inside the cue
        pause = islands[index + 1][0] - islands[index][1]
        if pause >= LONG_PAUSE or allowed[best] == 2 or (pause >= BARE_PAUSE and (allowed[best] == 1 or not punctuated)):
            cuts.append((best, index + 1))
            floor_offset = best
    pieces, offset, island = [], 0, 0
    for cut_offset, cut_island in cuts + [(len(text), len(islands))]:
        if cut_island > island and text[offset:cut_offset].strip():
            pieces.append({"text": text[offset:cut_offset], "islands": islands[island:cut_island]})
            offset, island = cut_offset, cut_island
    if not pieces:
        pieces = [{"text": text, "islands": islands}]
    index = 0
    while len(pieces) > 1 and index < len(pieces):       # a fragment of a few characters joins its nearer neighbour, unless the speaker really stopped
        piece = pieces[index]
        if int(_mass(piece["text"])[-1]) >= MIN_MASS:
            index += 1
            continue
        before = piece["islands"][0][0] - pieces[index - 1]["islands"][-1][1] if index else LONG_PAUSE
        after = pieces[index + 1]["islands"][0][0] - piece["islands"][-1][1] if index + 1 < len(pieces) else LONG_PAUSE
        if min(before, after) >= LONG_PAUSE:
            index += 1
            continue
        if before <= after:
            pieces[index - 1] = {"text": pieces[index - 1]["text"] + piece["text"], "islands": pieces[index - 1]["islands"] + piece["islands"]}
            del pieces[index]
        else:
            pieces[index + 1] = {"text": piece["text"] + pieces[index + 1]["text"], "islands": piece["islands"] + pieces[index + 1]["islands"]}
            del pieces[index]
    result = []
    for piece in pieces:
        result += _cut_long(piece, sound, language)
    return [{"start": item["islands"][0][0] * STEP, "end": item["islands"][-1][1] * STEP, "text": item["text"].strip()} for item in result]


def _cut_long(piece: dict, sound: Sound, language: str) -> list[dict]:
    """Cut a piece without usable pauses: at sentence ends, and wherever it is too long to read, at the best comma."""
    text, islands = piece["text"], piece["islands"]
    mass = _mass(text)
    total = int(mass[-1])
    duration = (islands[-1][1] - islands[0][0]) * STEP
    allowed = boundaries(text, [], language)
    sentence = [offset for offset, strength in allowed.items() if strength == 2 and min(mass[offset], total - mass[offset]) >= 7]
    too_long = duration > MAX_DURATION or total > MAX_MASS
    if not sentence and not too_long:
        return [piece]
    options = sentence or [offset for offset in allowed if min(mass[offset], total - mass[offset]) >= 5]
    if not options:
        return [piece]
    # the most even cut, but a comma or the end of a clause is worth a clearly uneven one: a clause kept whole reads
    # and translates better (and text without any punctuation still has clauses)
    lean = leanings(text, language)
    best = min(options, key=lambda offset: abs(mass[offset] - total / 2) - max(4.0, 0.3 * total) * (allowed[offset] + lean.get(offset, 0.0)))
    voiced_total = sum(end - start for start, end in islands)
    moment = sound.softest(_time_at(mass[best] / total, islands)) if voiced_total else islands[0][0]
    moment = min(max(moment, islands[0][0] + 20), islands[-1][1] - 20)
    if not islands[0][0] < moment < islands[-1][1]:
        return [piece]
    left = [(start, min(end, moment)) for start, end in islands if start < moment]
    right = [(max(start, moment), end) for start, end in islands if end > moment]
    return _cut_long({"text": text[:best], "islands": left}, sound, language) + _cut_long({"text": text[best:], "islands": right}, sound, language)


def _cut_by_words(words: list[dict]) -> list[dict]:
    """Without a usable waveform: the recogniser's word times, cut at long gaps, sentence ends and over-long runs."""
    def length(items: list[dict]) -> int:
        return sum(len(item["w"].strip()) for item in items)

    def too_long(items: list[dict]) -> list[list[dict]]:
        if len(items) < 4 or (items[-1]["e"] - items[0]["s"] <= MAX_DURATION and length(items) <= MAX_MASS):
            return [items]
        cut = next((p for p in range(len(items) - 1, len(items) // 3, -1) if items[p - 1]["w"].strip()[-1:] in SOFT_BREAK + SENTENCE_END), None)
        cut = cut or max(range(len(items) // 3 + 1, len(items) - 1), key=lambda p: items[p]["s"] - items[p - 1]["e"], default=len(items) // 2)
        return too_long(items[:cut]) + too_long(items[cut:])
    cuts, run_start = {i for i in range(1, len(words)) if words[i]["s"] - words[i - 1]["e"] >= 700}, 0
    for index in range(len(words) - 1):
        if index + 1 in cuts:
            run_start = index + 1
        elif words[index]["w"].strip()[-1:] in SENTENCE_END:
            run = words[run_start:index + 1]
            if length(run) >= 7 or run[-1]["e"] - run[0]["s"] >= 1500:
                cuts.add(index + 1)
                run_start = index + 1
    pieces, previous = [], 0
    for cut in sorted(cuts) + [len(words)]:
        if cut > previous:
            pieces += too_long(words[previous:cut])
        previous = cut
    return [{"start": piece[0]["s"], "end": piece[-1]["e"], "text": "".join(word["w"] for word in piece).strip()} for piece in pieces]


def build_cues(segments: list[dict], *, peaks=None, speech: list[list[int]] | None = None, terms: list[dict] | None = None, language: str = "ja",
               floor: int = 0, ceiling: int | None = None) -> list[dict]:
    """Cues (without ids) from recogniser segments: {start, end, text, words: [{s, e, w, p}], logprob, no_speech, ratio} in ms."""
    sound = Sound(peaks, speech) if peaks is not None and len(peaks) else None
    segments = sorted(segments, key=lambda item: (item["start"], item["end"]))
    if sound is not None:
        segments = _without_echoes(segments, sound)
    edges = [{"start": item["start"], "end": item["end"]} for item in segments]
    if sound is not None:
        edges = snap(edges, sound, floor=floor, ceiling=ceiling)
    cues = []
    for segment, edge in zip(segments, edges):
        words = [word for word in segment.get("words") or [] if word["w"].strip()]
        text = ("".join(word["w"] for word in words) if words else segment["text"]).strip()
        if not text:
            continue
        first, last = edge["start"] // STEP, edge["end"] // STEP
        if sound is not None and edge.get("snapped") and last - first >= 10:
            pieces = _cut_by_sound(text, words, first, last, sound, language)
        elif words:
            pieces = _cut_by_words(words)
        else:
            pieces = [{"start": segment["start"], "end": segment["end"], "text": text}]
        probabilities = [word["p"] for word in words if word.get("p") is not None]
        quality = {"logprob": segment.get("logprob"), "no_speech": segment.get("no_speech"), "ratio": segment.get("ratio"),
                   "prob": round(sum(probabilities) / len(probabilities), 3) if probabilities else None}
        for piece in pieces:
            if piece["text"]:
                cues.append({"start": piece["start"], "end": max(piece["end"], piece["start"] + 100), "source_by": "asr", "asr": quality,
                             "source": glossary.apply_asr_fixes(piece["text"], terms or [])})
    return cues


def _without_echoes(segments: list[dict], sound: Sound) -> list[dict]:
    """Drops a short word the recogniser wrote twice: once on its own into the silence before it is said, and again
    as the beginning of the next segment ("じゃあ" / "じゃあ、明日の午後に…")."""
    bare = [("".join(char for char in item["text"] if char not in PUNCTUATION), item) for item in segments]
    kept = []
    for index, (text, item) in enumerate(bare):
        following = bare[index + 1][0] if index + 1 < len(bare) else ""
        echo = 0 < len(text) <= 8 and len(following) > len(text) and following.startswith(text)
        if echo and sound.reliable(item["start"] // STEP, item["end"] // STEP) and not sound.active[item["start"] // STEP:item["end"] // STEP].any():
            continue
        kept.append(item)
    return kept


def snap(cues: list[dict], sound: Sound, *, floor: int = 0, ceiling: int | None = None) -> list[dict]:
    """Put each item's start on the onset of its voice and its end where the voice stops. Marks what it could place."""
    cues = sorted(cues, key=lambda cue: (cue["start"], cue["end"]))
    raw = [(cue["start"] // STEP, max(cue["start"] // STEP + 1, cue["end"] // STEP)) for cue in cues]
    top = sound.total if ceiling is None else min(sound.total, ceiling // STEP)
    previous_end = floor // STEP
    for index, cue in enumerate(cues):
        first, last = raw[index]
        if not sound.reliable(first - 50, last + 50):
            previous_end = last
            continue
        next_first, next_last = raw[index + 1] if index + 1 < len(cues) else (top, top)
        # --- start: never before the previous item's voice has ended, and not in music or noise that comes before the voice
        origin = sound.next_heard(max(first, previous_end), last - 10)
        if origin < sound.total and sound.active[origin:origin + 3].all():
            start = sound.voice_start(origin, max(previous_end, origin - 150)) if previous_end < origin else origin
        else:
            start = sound.next_onset(origin, min(last, origin + 300))
            if start is None and not sound.active[origin:last].any():
                # nothing sounds in this item's own time: the recogniser wrote a short word ("はい") into the pause before
                # it is said. It is the next voice - if that leaves the following item a voice of its own.
                ahead = sound.next_onset(last, min(top, last + LONG_PAUSE, next_last - QUIET_END))
                stop = sound.voice_end(ahead, min(top, next_last - QUIET_END)) if ahead is not None else None
                if stop is not None and sound.next_onset(stop, min(top, next_last + PAUSE)) is not None:
                    cue["start"], cue["end"], cue["snapped"] = ahead * STEP, stop * STEP, True
                    previous_end = stop
                    continue
            start = origin if start is None else start
        # --- end: follow the voice past the recognised end (the next item's first word usually claims that time)
        probe = max(start + 1, last - 1)
        voiced = probe if sound.active[max(start, probe - 3):probe + 1].any() else None
        sounded = None
        if voiced is None:
            sounded = sound.last_sound(probe, start)
            resumed = sound.next_onset(probe, min(top, probe + QUIET_END))
            if sounded is not None and resumed is not None and resumed - sounded < QUIET_END:
                voiced = resumed                 # the recognised end fell into the gap of a consonant: the voice goes on
        limit = min(top, max(next_first, min(next_first + 60, next_last - 20)), last + 300)
        if voiced is not None:
            end = sound.voice_end(voiced, limit)
            if end is None:                      # no pause before the next item: the speech is continuous, keep the boundary
                end = min(next_first, top) if next_first > start + 10 else last
            else:
                end = sound.late_syllable(end, limit)
        else:
            end = sound.late_syllable(sounded + 1, limit) if sounded is not None else last
        end = max(start + 10, end)
        cue["start"], cue["end"], cue["snapped"] = start * STEP, end * STEP, True
        previous_end = end
    return cues


def settle(cues: list[dict], *, floor: int = 0, ceiling: int | None = None) -> list[dict]:
    """Give each cue a little lead-in/out and a minimum display time without touching its neighbours.
    `floor`/`ceiling` are the times of the cues before and after this run (when re-recognising a range)."""
    cues = sorted(cues, key=lambda cue: (cue["start"], cue["end"]))
    for index, cue in enumerate(cues):
        earliest = (cues[index - 1]["end"] + MIN_GAP) if index else floor
        cue["start"] = min(cue["start"], max(earliest, cue["start"] - LEAD_IN))
        latest = (cues[index + 1]["start"] - LEAD_IN - MIN_GAP) if index + 1 < len(cues) else ceiling
        wanted = max(cue["end"] + LEAD_OUT, cue["start"] + MIN_SHOW)
        cue["end"] = max(cue["end"], min(wanted, latest)) if latest is not None else wanted
        cue["end"] = max(cue["end"], cue["start"] + 100)
    return cues
