"""Early references: two passes must agree, the final stays the authority.

The bookkeeping (``audio/early.py``), the parser's ``peek``, pacing, and the live
pipeline's use of them. No speech model, ffmpeg, GPU or network: transcripts are given.
"""

import copy
from dataclasses import replace as changed
from types import SimpleNamespace

import pytest
from processor_factory import make_processor

from audio.config import AudioPipelineConfig
from audio.detector import UtteranceDetector
from audio.early import MAX_CONFIRM_TRIES, EarlyReferences, confirm, outranks
from audio.metrics import PipelineMetrics
from audio.partials import PartialMailbox, PartialScheduler, PartialSnapshot, PassPacer
from audio.pipeline import early_references_on, pause_frames
from audio.segmenter import Segmenter
from audio.sender import ReferenceSender
from audio.stt import Transcription
from audio.stt_gguf import MultiModelSpeechToText
from core.verse_parser import Reference, StreamingParser

pytestmark = pytest.mark.audio

VOICED = b"\x01" * 960  # 30 ms
SILENT = b"\x00" * 960
JOHN = "Evangelija pagal Joną 3 skyrius 16 eilutė"


def _ref(verse=16, end=None, confidence="high", **kwargs) -> Reference:
    return Reference("John", 3, verse, end, confidence=confidence, **kwargs)


def _names(refs) -> list[str]:
    return [str(r) for r in refs]


# ---------------------------------------------------------------------------
# Agreement
# ---------------------------------------------------------------------------
def test_a_verse_is_ready_once_two_passes_in_a_row_report_it():
    early = EarlyReferences()
    assert early.agreed(1, [_ref()]) == []
    ready = early.agreed(1, [_ref()])
    assert _names(ready) == ["John 3:16"]
    early.mark_sent(ready[0])
    assert early.agreed(1, [_ref()]) == []  # once is enough


def test_a_number_still_being_spoken_is_not_sent():
    """ "dvidešimt" then "dvidešimt antra": the passes disagree, so 3:20 never goes out."""
    early = EarlyReferences()
    assert early.agreed(1, [_ref(20)]) == []
    assert early.agreed(1, [_ref(22)]) == []
    assert _names(early.agreed(1, [_ref(22)])) == ["John 3:22"]


def test_a_verse_that_may_become_a_range_waits():
    early = EarlyReferences()
    early.agreed(1, [_ref()], range_may_follow=True)
    assert early.agreed(1, [_ref()], range_may_follow=True) == []
    assert _names(early.agreed(1, [_ref()])) == ["John 3:16"]  # the words after it came


def test_only_the_last_verse_waits_for_a_range_and_a_whole_range_does_not():
    early = EarlyReferences()
    verses = [_ref(16), _ref(20)]
    early.agreed(1, verses, range_may_follow=True)
    assert _names(early.agreed(1, verses, range_may_follow=True)) == ["John 3:16"]
    early.agreed(2, [_ref(16, 18)], range_may_follow=True)
    assert _names(early.agreed(2, [_ref(16, 18)], range_may_follow=True)) == ["John 3:16-18"]


@pytest.mark.parametrize(
    ("text", "open_"),
    [
        ("Jono šeštas skyrius nuo penktos", True),
        ("Jono šeštas skyrius nuo penktos eilutės", True),
        ("Jono šeštas skyrius nuo penktos iki", True),
        ("Jono šeštas skyrius penkta", True),
        ("Jono šeštas skyrius penkta eilutė ir dvi", True),
        ("Judo laiško dvidešimto skyriaus", True),
        ("Jono šeštas skyrius penkta eilutė", False),
        ("Jono šeštas skyrius penkta eilutė sako", False),
        ("Jono šeštas skyrius nuo penktos eilutės, kur Jėzus", False),
        ("", False),
    ],
)
def test_where_a_range_may_follow(text, open_):
    assert StreamingParser(language="lt").parser.range_may_follow(text) is open_


@pytest.mark.parametrize(
    ("text", "open_"),
    [
        ("Jono šeštas skyrius nuo penktos", True),
        ("Jono šeštas skyrius nuo penktos eilutės", True),
        ("Jono šeštas skyrius nuo penktos iki", True),
        ("Jono šeštas skyrius penkta ir", True),
        ("Jono šeštas skyrius penkta", False),
        ("Jono šeštas skyrius nuo penktos iki devintos", False),
        ("Jono šeštas skyrius nuo penktos ir šešta eilutė", False),
    ],
)
def test_in_a_pause_only_an_announced_range_may_follow(text, open_):
    parser = StreamingParser(language="lt").parser
    assert parser.range_may_follow(text, paused=True) is open_


@pytest.mark.parametrize(
    ("text", "grows"),
    [
        ("Romiečiams aštuntas skyrius dvidešimt", True),
        ("Romiečiams aštuntas skyrius dvidešim...", True),
        ("Jono šeštas skyrius nuo penktos iki dvidešimt", True),
        ("Psalmė šimtas", True),
        ("Romiečiams aštuntas skyrius dvidešimta", False),
        ("Romiečiams aštuntas skyrius dvidešimt aštunta", False),
        ("Romiečiams aštuntas skyrius dvidešimt eilutė", False),
        ("Romiečiams aštuntas skyrius penkta", False),
        ("Romiečiams 8 skyrius 20", False),
        ("", False),
    ],
)
def test_a_number_that_one_more_word_can_change(text, grows):
    assert StreamingParser(language="lt").parser.number_may_grow(text) is grows


def test_english_numbers_are_never_held():
    assert StreamingParser(language="en").parser.number_may_grow("Romans 8 dvidešimt") is False


def test_a_range_whose_end_may_still_grow_waits_too():
    early = EarlyReferences()
    for _ in range(3):
        assert early.agreed(1, [_ref(5, 20)], number_may_grow=True) == []
    assert _names(early.agreed(1, [_ref(5, 20)])) == ["John 3:5-20"]


def test_waiting_ends_once_a_verse_is_sent_or_given_up_on():
    early = EarlyReferences()
    assert not early.waiting()
    early.agreed(1, [_ref()])
    assert early.waiting()
    early.mark_sent(_ref())
    assert not early.waiting()
    early.agreed(1, [_ref(14), _ref()])  # heard before one already sent: never sent
    assert not early.waiting()
    early.agreed(2, [_ref(), _ref(20)])
    assert early.waiting()
    early.leave_to_final(_ref())  # it blocks the one after it too
    assert not early.waiting()
    early.agreed(3, [_ref()])
    early.close(3)
    assert not early.waiting()


def test_a_growing_range_is_a_different_verse():
    early = EarlyReferences()
    early.agreed(1, [_ref(16)])
    assert early.agreed(1, [_ref(16, 18)]) == []


def test_a_pass_without_it_breaks_the_run():
    early = EarlyReferences()
    early.agreed(1, [_ref()])
    early.agreed(1, [])
    assert early.agreed(1, [_ref()]) == []


def test_passes_of_two_utterances_never_agree():
    early = EarlyReferences()
    early.agreed(1, [_ref()])
    assert early.agreed(2, [_ref()]) == []


def test_close_returns_what_was_sent_for_that_utterance_only():
    early = EarlyReferences()
    early.agreed(1, [_ref()])
    early.mark_sent(early.agreed(1, [_ref()])[0])
    assert early.close(2) == {}
    assert early.close(None) == {}
    assert _names(early.close(1).values()) == ["John 3:16"]
    assert early.close(1) == {}


def test_an_unconfirmed_verse_is_offered_a_limited_number_of_times():
    early = EarlyReferences()
    early.agreed(1, [_ref()])
    for _ in range(MAX_CONFIRM_TRIES):
        ready = early.agreed(1, [_ref()])
        assert ready
        early.mark_unconfirmed(ready[0])
    assert early.agreed(1, [_ref()]) == []


def test_no_verse_overtakes_one_spoken_before_it():
    early = EarlyReferences()
    first, second = _ref(16), _ref(20)
    early.agreed(1, [second])
    assert early.agreed(1, [first, second]) == []  # agreed on, but the first is new
    assert early.agreed(1, [first, second]) == [first, second]
    early.leave_to_final(first)
    assert early.agreed(1, [first, second]) == []


def test_a_verse_heard_late_before_one_already_sent_waits_for_the_final():
    early = EarlyReferences()
    first, sent, third = _ref(16), _ref(20), _ref(22)
    early.agreed(1, [sent])
    early.mark_sent(early.agreed(1, [sent])[0])
    early.agreed(1, [first, sent, third])
    assert early.agreed(1, [first, sent, third]) == []
    early.agreed(1, [sent, third])
    assert early.agreed(1, [sent, third]) == [third]


def test_confirm_stops_at_the_first_verse_not_shared():
    assert confirm([_ref(16), _ref(20)], [_ref(20)]) == []


def test_confirm_keeps_only_exactly_shared_verses_with_a_finals_confidence():
    candidates = [_ref(16, confidence="medium"), _ref(20)]
    alternate = [_ref(16, confidence="high"), _ref(20, 21)]
    confirmed = confirm(candidates, alternate)
    assert [(str(r), r.confidence) for r in confirmed] == [("John 3:16", "high")]


def test_confirm_promotes_a_verse_both_inferred_as_a_final_does():
    candidates, alternate = ([_ref(confidence="low", inferred=True)] for _ in range(2))
    assert confirm(candidates, alternate)[0].confidence == "medium"


def test_outranks_only_when_the_final_is_surer():
    assert outranks(_ref(confidence="high"), _ref(confidence="medium"))
    assert not outranks(_ref(confidence="medium"), _ref(confidence="medium"))
    assert not outranks(_ref(confidence="low"), _ref(confidence="high"))


# ---------------------------------------------------------------------------
# peek: a look that changes nothing
# ---------------------------------------------------------------------------
def _parser(**kwargs) -> StreamingParser:
    return StreamingParser(language="lt", hold_chapter_only=True, **kwargs)


def _state(parser) -> dict:
    names = ("ctx", "carry", "_held", "_held_text", "_ctx_t", "_book_t")
    return copy.deepcopy({name: getattr(parser, name) for name in names})


def test_peek_reports_what_feed_would_and_changes_nothing():
    parser = _parser()
    parser.feed("Atsiverskime Evangelija pagal Joną 3 skyrius", 0.0)
    before = _state(parser)

    peeked = parser.peek("skaitome 16 eilutę ir toliau", 5.0)

    assert _state(parser) == before
    assert _names(peeked) == ["John 3:16"]
    assert "John 3:16" in _names(parser.feed("skaitome 16 eilutę ir toliau", 5.0))


def test_peek_leaves_out_a_chapter_alone_and_a_held_one():
    parser = _parser()
    assert parser.peek("Romiečiams 5 skyrius", 0.0) == []
    parser.feed("Romiečiams 5 skyrius", 0.0)
    assert parser.peek("ir skaitome toliau", 5.0) == []


def test_peek_stops_at_a_chapter_the_final_would_report_first():
    parser = _parser()
    parser.feed("Atsiverskime Romiečiams 5 skyrius", 0.0)
    assert parser.peek(JOHN, 5.0) == []
    assert _names(parser.feed(JOHN, 5.0)) == ["Romans 5", "John 3:16"]


def test_peek_fresh_ignores_the_context():
    parser = _parser()
    parser.feed(JOHN, 0.0)
    assert _names(parser.peek("ir 18 eilutė", 5.0)) == ["John 3:18"]
    assert parser.peek("ir 18 eilutė", 5.0, fresh=True) == []


def test_detector_peek_skips_a_shaky_decode_and_an_unselected_languages_context():
    detector = UtteranceDetector(["kmynas"], languages=("lt",))
    detector.detect(Transcription(JOHN, 0.0), "lt", 0.0)
    said = Transcription("ir 18 eilutė", 0.0)
    assert _names(detector.peek(said, "lt", 5.0)) == ["John 3:18"]
    assert detector.peek(Transcription("ir 18 eilutė", 0.0, "loop"), "lt", 5.0) == []
    detector.last_parser_language = "en"
    assert detector.peek(said, "lt", 5.0) == []


# ---------------------------------------------------------------------------
# Schedule and pacing
# ---------------------------------------------------------------------------
def test_the_early_schedule_uses_its_own_interval():
    schedule = PartialScheduler.for_early_references(AudioPipelineConfig())
    assert (schedule.interval_frames, schedule.min_frames) == (17, 33)


def test_the_pacer_rests_in_proportion_to_the_pass():
    pacer = PassPacer(0.5)
    assert pacer.ready(0.0)
    assert pacer.ran(10.0, 12.0) == 13.0
    assert not pacer.ready(12.9)
    assert pacer.ready(13.0)


@pytest.mark.parametrize("rest", [-0.1, float("nan")])
def test_a_bad_rest_is_refused(rest):
    with pytest.raises(ValueError, match="rest"):
        PassPacer(rest)


def test_the_pacer_can_be_hurried():
    pacer = PassPacer(2.0)
    pacer.ran(10.0, 11.0)
    assert not pacer.ready(11.0)
    pacer.hurry()
    assert pacer.ready(11.0)


@pytest.mark.parametrize(
    ("engine", "asked", "on"),
    [
        ("kmynas", True, True),
        ("kmynas+canary", True, True),
        ("canary", True, False),
        ("whisper", True, False),
        ("kmynas", False, False),
    ],
)
def test_only_the_kmynas_engines_send_early(engine, asked, on):
    config = AudioPipelineConfig(stt_engine=engine, early_references=asked)
    assert early_references_on(config) is on


# ---------------------------------------------------------------------------
# The pipeline
# ---------------------------------------------------------------------------
class _Stt:
    """Scripted passes, second-model checks and finals; calls are counted."""

    language = "lt"

    def __init__(self, partials=(), seconds=(), final=None):
        self.partials, self.seconds, self.final = list(partials), list(seconds), final
        self.second_calls = 0

    def transcribe_partial(self, pcm, language):  # noqa: ARG002
        return self.partials.pop(0)

    def transcribe_second(self, pcm, language):  # noqa: ARG002
        self.second_calls += 1
        return self.seconds.pop(0)

    def transcribe_utterance(self, pcm, language=None):  # noqa: ARG002
        return self.final


class _Transcripts:
    def __init__(self, armed=False):
        self.armed = armed
        self.sent: list[str] = []

    def submit(self, text, language):  # noqa: ARG002
        self.sent.append(text)


def _processor(stt, engine="kmynas", armed=False, **config):
    settings = AudioPipelineConfig(language="lt", stt_engine=engine, **config)
    metrics = PipelineMetrics()
    proc = make_processor(
        config=settings,
        metrics=metrics,
        is_running=True,
        stt=stt,
        segmenter=Segmenter.from_config(lambda frame: frame == VOICED, settings),
        sender=ReferenceSender("http://unused", settings, metrics),
        transcript_sender=_Transcripts(armed),
    )
    proc._local.detector = UtteranceDetector(engine.split("+"), languages=("lt",))
    return proc


def _said(text, low=None) -> Transcription:
    return Transcription(text, 1.0, low)


def _pass(proc, frames, utterance=1) -> None:
    proc._process_partial(PartialSnapshot(utterance, "lt", tuple([VOICED] * frames)))


def _final(proc, utterance=1):
    frames = [VOICED] * 200
    proc._final_utterances[id(frames)] = utterance
    return proc._detect_references("lt", frames)[1]


def _queued(proc) -> list[tuple[str, str]]:
    refs = [ref for _, ref in list(proc.sender._queue.queue)]
    return [(str(ref), ref.confidence) for ref in refs]


def test_an_agreed_verse_is_sent_before_the_final_and_not_again():
    proc = _processor(_Stt([_said(JOHN), _said(JOHN)], final=_said(JOHN + " ir taip")))
    _pass(proc, 100)
    assert _queued(proc) == []
    _pass(proc, 120)
    assert _queued(proc) == [("John 3:16", "high")]
    proc.sender.recent_references.clear()  # the dedup window has long passed

    references = _final(proc)

    assert _names(references) == ["John 3:16"]  # still detected, and logged as such
    assert len(_queued(proc)) == 1
    assert proc.metrics.references_early == 1
    # The next utterance repeating it is a duplicate, as after an ordinary final.
    assert proc.sender._is_duplicate(_ref())


def test_the_final_sends_what_the_passes_missed():
    final = _said(JOHN + " ir Romiečiams 8 skyrius 28 eilutė")
    proc = _processor(_Stt([_said(JOHN), _said(JOHN)], final=final))
    _pass(proc, 100)
    _pass(proc, 120)
    _final(proc)
    assert [name for name, _ in _queued(proc)] == ["John 3:16", "Romans 8:28"]


def test_a_surer_final_is_sent_again_within_the_dedup_window():
    """Auto-approve "high" passed over the early medium one; the final must reach it."""
    proc = _processor(_Stt(final=_said(JOHN)))
    early = _ref(confidence="medium")
    proc._early.agreed(1, [early])
    proc._early.mark_sent(early)
    proc.sender.submit(early)
    _final(proc)
    assert _queued(proc) == [("John 3:16", "medium"), ("John 3:16", "high")]


def test_a_verse_skipped_as_a_duplicate_is_left_to_the_final():
    """Said again within the window, now surely: the first, unsure one must not be the last."""
    proc = _processor(_Stt([_said(JOHN)] * 3, final=_said(JOHN)))
    proc.sender.submit(_ref(confidence="low"))
    for frames in (100, 120, 140):
        _pass(proc, frames)
    assert proc.metrics.references_early == 0
    assert proc.metrics.references_deduplicated == 1
    proc.sender.recent_references.clear()  # the window passes before the final
    _final(proc)
    assert _queued(proc) == [("John 3:16", "low"), ("John 3:16", "high")]


def test_the_last_verse_spoken_is_the_last_one_sent():
    """The passes read "16", the final "16-18", with Romans 8:28 already sent after it."""
    romans = " ir Romiečiams 8 skyrius 28 eilutė"
    final = _said("Evangelija pagal Joną 3 skyrius 16-18 eilutės" + romans)
    proc = _processor(_Stt([_said(JOHN + romans)] * 2, final=final))
    _pass(proc, 100)
    _pass(proc, 120)
    _final(proc)
    names = [name for name, _ in _queued(proc)]
    assert names == ["John 3:16", "Romans 8:28", "John 3:16-18", "Romans 8:28"]


def test_another_utterances_final_does_not_swallow_a_verse():
    proc = _processor(_Stt([_said(JOHN), _said(JOHN)], final=_said(JOHN)))
    _pass(proc, 100, utterance=1)
    _pass(proc, 120, utterance=1)
    proc.sender.recent_references.clear()
    _final(proc, utterance=2)
    assert len(_queued(proc)) == 2


def test_passes_do_not_change_what_the_final_detects():
    text = "Atsiverskime Romiečiams 5 skyrius"
    with_passes = _processor(_Stt([_said(text), _said(text)], final=_said(text)))
    without = _processor(_Stt(final=_said(text)))
    _pass(with_passes, 100)
    _pass(with_passes, 120)
    for proc in (with_passes, without):
        _final(proc)
    states = [_state(p._local.detector.streaming_parsers["lt"]) for p in (with_passes, without)]
    for state in states:  # the clock differs between the two runs
        state.pop("_ctx_t"), state.pop("_book_t")
    assert states[0] == states[1]
    assert _queued(with_passes) == _queued(without) == []


def test_two_models_send_early_only_what_both_hear():
    stt = _Stt([_said(JOHN)] * 3, seconds=[_said("Jonas trys"), _said(JOHN)])
    proc = _processor(stt, engine="kmynas+canary")
    _pass(proc, 100)
    assert stt.second_calls == 0  # nothing to confirm yet
    _pass(proc, 120)
    assert (stt.second_calls, _queued(proc)) == (1, [])
    _pass(proc, 140)
    assert (stt.second_calls, _queued(proc)) == (2, [("John 3:16", "high")])


def test_the_second_model_is_not_asked_while_a_final_waits():
    stt = _Stt([_said(JOHN)] * 2)
    proc = _processor(stt, engine="kmynas+canary")
    _pass(proc, 100)
    proc.vad_queue.put(("lt", [VOICED]))
    _pass(proc, 120)
    assert stt.second_calls == 0
    assert _queued(proc) == []


def test_the_passes_feed_follow_along_only_while_it_is_armed():
    proc = _processor(_Stt([_said("vienas"), _said("vienas du")]))
    _pass(proc, 100)
    proc.transcript_sender.armed = True
    _pass(proc, 120)
    assert proc.transcript_sender.sent == ["vienas du"]


def test_partial_transcripts_off_keeps_early_references_but_posts_nothing():
    proc = _processor(_Stt([_said(JOHN), _said(JOHN)]), armed=True, partial_transcripts=False)
    _pass(proc, 100)
    _pass(proc, 120)
    assert len(_queued(proc)) == 1
    assert proc.transcript_sender.sent == []


class _Stream:
    def __init__(self, proc, frames):
        self._proc, self._frames, self.failed = proc, list(frames), False
        self.audio_queue = SimpleNamespace(qsize=lambda: 0)

    def get_audio_frame(self, duration_ms):  # noqa: ARG002
        if self._frames:
            return self._frames.pop(0)
        self._proc.is_running = False
        return None


def _run_vad(proc, frames) -> None:
    proc.audio_capture = _Stream(proc, frames)
    proc.is_running = True
    proc._vad_loop()


def test_snapshots_are_taken_while_disarmed_but_not_in_a_pause():
    proc = _processor(_Stt())
    _run_vad(proc, [VOICED] * 40)
    assert len(proc._partial_mailbox.take().frames) == 34
    _run_vad(proc, [SILENT] * 12)  # due at frame 51: six new voiced frames since
    assert len(proc._partial_mailbox.take().frames) == 40
    _run_vad(proc, [SILENT] * 20)  # due at frame 68: nothing new
    assert proc._partial_mailbox.take() is None


def test_a_language_the_model_does_not_take_gets_no_snapshot():
    proc = _processor(_Stt(), armed=True)
    proc._capture_language = "en"
    _run_vad(proc, [VOICED] * 40)
    assert proc._partial_mailbox.take() is None


def test_a_queued_final_knows_its_utterance():
    proc = _processor(_Stt())
    _run_vad(proc, [VOICED] * 40 + [SILENT] * 51)
    _, frames = proc.vad_queue.get_nowait()
    assert proc._final_utterances == {id(frames): 1}


def test_the_worker_rests_after_a_pass_but_takes_a_final():
    calls: list[str] = []
    proc = _processor(None, early_rest=1000.0)

    class _Order(_Stt):
        def transcribe_partial(self, pcm, language):  # noqa: ARG002
            calls.append("pass")
            proc._partial_mailbox.put(PartialSnapshot(1, "lt", tuple([VOICED] * 80)))
            proc.vad_queue.put(("lt", [VOICED] * 80))
            return _said("vienas")

        def transcribe_utterance(self, pcm, language=None):  # noqa: ARG002
            calls.append("final")
            proc.is_running = False
            return _said("vienas du")

    proc.stt = _Order()
    proc._init_thread_local_parsers = lambda: None
    # A pass that takes measurable time, whatever the platform clock's resolution.
    proc._pass_pacer.ran = lambda started, ended: PassPacer.ran(
        proc._pass_pacer, started, ended + 1.0
    )
    proc._partial_mailbox.put(PartialSnapshot(1, "lt", tuple([VOICED] * 60)))
    proc._transcription_loop()
    assert calls == ["pass", "final"]
    assert proc._partial_mailbox.take() is not None  # it was left waiting


def test_the_first_verse_of_a_range_still_being_said_waits():
    """ "nuo 16" heard twice, then "iki 18": only the range goes out."""
    start = "Evangelija pagal Joną 3 skyrius nuo 16"
    whole = f"{start} iki 18 eilutės, sako"
    proc = _processor(_Stt([_said(start), _said(start), _said(whole), _said(whole)]))
    for n in range(3):
        _pass(proc, 100 + 20 * n)
        assert _queued(proc) == []
    _pass(proc, 160)
    assert _queued(proc) == [("John 3:16-18", "high")]


def test_a_pause_needs_no_second_pass_and_transcribes_nothing_again():
    start = "Evangelija pagal Joną 3 skyrius 16"
    stt = _Stt([_said(start)])
    proc = _processor(stt)
    _pass(proc, 100)
    assert _queued(proc) == []
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 100), paused=True))
    assert [name for name, _ in _queued(proc)] == ["John 3:16"]
    assert stt.partials == []
    assert proc.metrics.partials_transcribed == 1


@pytest.mark.parametrize("end", ["nuo 16", "nuo 16 eilutės", "nuo 16 iki", "16 eilutė ir"])
def test_an_announced_range_waits_through_a_pause(end):
    proc = _processor(_Stt([_said(f"Evangelija pagal Joną 3 skyrius {end}")]))
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 100), paused=True))
    assert _queued(proc) == []


def test_a_pause_inside_a_number_does_not_send_the_smaller_verse():
    start = "Romiečiams aštuntas skyrius dvidešimt"
    proc = _processor(_Stt([_said(start), _said(f"{start} aštunta eilutė")]))
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 100), paused=True))
    assert _queued(proc) == []
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 140), paused=True))
    assert [name for name, _ in _queued(proc)] == ["Romans 8:28"]


def test_a_pause_does_not_ask_the_second_model_about_the_same_audio_again():
    stt = _Stt([_said(JOHN)] * 3, seconds=[_said("Jonas trys"), _said(JOHN)])
    proc = _processor(stt, engine="kmynas+canary")
    _pass(proc, 100)
    _pass(proc, 120)
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 120), paused=True))
    assert stt.second_calls == 1
    _pass(proc, 140)
    assert _queued(proc) == [("John 3:16", "high")]


def test_a_failed_pass_or_another_utterance_is_not_reused_in_a_pause():
    stt = _Stt([changed(_said(""), failed=True), _said("Evangelija"), _said(JOHN)])
    proc = _processor(stt)
    _pass(proc, 100)
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 100), paused=True))
    proc._process_partial(PartialSnapshot(2, "lt", tuple([VOICED] * 100), paused=True))
    assert stt.partials == []
    assert [name for name, _ in _queued(proc)] == ["John 3:16"]


def test_a_pause_in_a_language_the_model_does_not_take_gets_no_snapshot():
    proc = _processor(_Stt())
    proc._capture_language = "en"
    _run_vad(proc, [VOICED] * 20 + [SILENT] * 12)
    assert proc._partial_mailbox.take() is None


def test_a_pause_with_new_audio_is_transcribed():
    proc = _processor(_Stt([_said("Evangelija"), _said(JOHN)]))
    _pass(proc, 100)
    proc._process_partial(PartialSnapshot(1, "lt", tuple([VOICED] * 120), paused=True))
    assert [name for name, _ in _queued(proc)] == ["John 3:16"]


def test_a_pause_gets_one_snapshot_and_zero_turns_it_off():
    proc = _processor(_Stt())
    _run_vad(proc, [VOICED] * 35 + [SILENT] * 9)
    assert not proc._partial_mailbox.take().paused  # 0.3 s is ten frames
    _run_vad(proc, [SILENT])
    snapshot = proc._partial_mailbox.take()
    assert (snapshot.paused, len(snapshot.frames)) == (True, 35)
    _run_vad(proc, [SILENT] * 30)
    assert proc._partial_mailbox.take() is None
    off = _processor(_Stt(), early_pause_s=0.0)
    _run_vad(off, [VOICED] * 20 + [SILENT] * 12)
    assert off._partial_mailbox.take() is None


@pytest.mark.parametrize("pause", [-0.1, float("nan")])
def test_a_bad_pause_is_refused(pause):
    with pytest.raises(ValueError, match="early_pause_s"):
        pause_frames(AudioPipelineConfig(early_pause_s=pause))


def test_a_pause_snapshot_does_not_wait_for_the_rest():
    mailbox = PartialMailbox()
    mailbox.put(PartialSnapshot(1, "lt", (VOICED,)))
    assert mailbox.take(paused_only=True) is None
    assert mailbox.take() is not None
    mailbox.put(PartialSnapshot(1, "lt", (VOICED,), paused=True))
    assert mailbox.take(paused_only=True) is not None


@pytest.mark.parametrize(
    ("heard", "paused", "passes"), [(JOHN, False, 2), ("vienas", False, 1), ("vienas", True, 2)]
)
def test_the_worker_skips_the_rest_for_a_waiting_verse_or_a_pause(heard, paused, passes):
    calls: list[str] = []
    proc = _processor(None, early_rest=1000.0)

    class _Worker(_Stt):
        def transcribe_partial(self, pcm, language):  # noqa: ARG002
            calls.append("pass")
            if len(calls) == 1:
                frames = tuple([VOICED] * 80)
                proc._partial_mailbox.put(PartialSnapshot(1, "lt", frames, paused))
            return _said(heard)

    proc.stt = _Worker()
    proc._init_thread_local_parsers = lambda: None
    proc._pass_pacer.ran = lambda started, ended: PassPacer.ran(
        proc._pass_pacer, started, ended + 1.0
    )
    real_get = proc.vad_queue.get

    def get(block=True, timeout=None):  # noqa: ARG001
        if block:  # no final and no pass to run: stop the worker
            proc.is_running = False
        return real_get(block=False)

    proc.vad_queue.get = get
    proc._partial_mailbox.put(PartialSnapshot(1, "lt", tuple([VOICED] * 60)))
    proc._transcription_loop()
    assert len(calls) == passes


# ---------------------------------------------------------------------------
# The second model alone
# ---------------------------------------------------------------------------
class _Model:
    def __init__(self, name):
        self.name, self.calls = name, 0

    def transcribe(self, audio, language):  # noqa: ARG002
        self.calls += 1
        return Transcription(self.name, 0.0, source=self.name)


def test_transcribe_second_runs_the_second_model_only():
    models = [_Model("kmynas"), _Model("canary")]
    stt = MultiModelSpeechToText(models, lambda: None, "lt")
    assert stt.transcribe_second(VOICED * 40, "lt").text == "canary"
    assert [m.calls for m in models] == [0, 1]
    assert stt.transcribe_second(VOICED * 40, "en") is None
    alone = MultiModelSpeechToText(models[:1], lambda: None, "lt")
    assert alone.transcribe_second(VOICED * 40, "lt") is None
