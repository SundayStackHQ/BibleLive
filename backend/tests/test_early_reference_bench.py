"""The early-reference benchmark's simulated worker and scoring (no cache, no model)."""

from dataclasses import replace as changed
from types import SimpleNamespace

import pytest

import benchmarks.early_reference_bench as early_bench
from audio.config import AudioPipelineConfig
from audio.detector import UtteranceDetector
from audio.stt import Transcription
from benchmarks.early_reference_bench import (
    Result,
    SimulatedSender,
    Utterance,
    compare_delivery,
    replay,
    summarize,
)
from benchmarks.run_benchmark import GoldItem
from core.verse_parser import Reference

pytestmark = pytest.mark.audio

JOHN = "Evangelija pagal Joną 3 skyrius 16 eilutė"
FRAME = b"\x00" * 960


def _utterance(final, start=0.0, passes=4) -> Utterance:
    """Passes due 1 s apart from ``start`` + 1; closes 5 s after ``start``."""
    snapshots = [(start + n, [FRAME] * (33 * n), False) for n in range(1, passes + 1)]
    return Utterance(start, start + 5.0, 5.0, snapshots, Transcription(final, 0.0))


def _replay(items, heard, *, check=None, rates=(0.0, 0.1, 0.0), rest=0.0, gold=()):
    """``heard``: the text of each pass by its audio length in frames."""

    def by_length(texts):
        return lambda audio: (texts.get(len(audio) // len(FRAME)), True)

    config = AudioPipelineConfig(stt_engine="kmynas", early_rest=rest)
    return replay(
        "synthetic",
        items,
        UtteranceDetector(["kmynas", "canary"][: 1 if check is None else 2], languages=("lt",)),
        "lt",
        by_length(heard),
        None if check is None else by_length(check),
        config,
        rates,
        gold,
    )


def test_an_agreed_verse_is_timed_against_its_final():
    gold = [GoldItem("synthetic", 1.0, 2.0, JOHN, "John", 3, 16, None)]
    result = _replay([_utterance(JOHN)], {66: JOHN, 99: JOHN}, gold=gold)
    [sent] = result.sent
    assert (sent.kind, sent.t_s, sent.gold) == ("early", 3.0, True)
    assert sent.saved_s == pytest.approx(5.5 - 3.0)  # the final takes 0.1 x 5 s after its close


def test_what_the_passes_missed_counts_as_no_saving():
    summary = summarize([_replay([_utterance(JOHN)], {})])
    assert (summary["spoken"], summary["early"], summary["saved_all_p50"]) == (1, 0, 0.0)


def test_wrong_cut_and_later_are_told_apart():
    early = {66: JOHN, 99: JOHN}
    kinds = {
        "wrong": ["nieko panašaus"],
        "cut": ["Evangelija pagal Joną 3 skyrius 16-18 eilutės"],
        "later": ["nieko panašaus", JOHN],
    }
    for kind, finals in kinds.items():
        items = [
            _utterance(text, start=10.0 * n, passes=0 if n else 4) for n, text in enumerate(finals)
        ]
        found = [s.kind for s in _replay(items, early).sent if s.kind != "final"]
        assert found == [kind]


def test_delivery_is_compared_with_early_references_off():
    good = _replay([_utterance(JOHN)], {66: JOHN, 99: JOHN})
    assert (good.lost, good.order, good.extra) == ([], [], 0)
    # An early verse the final does not report leaves another one on screen.
    other = "Romiečiams 8 skyrius 28 eilutė"
    finals = [_utterance("nieko"), _utterance(other, start=20.0, passes=0)]
    assert _replay(finals, {66: JOHN, 99: JOHN}).extra == 1


def test_a_reference_early_sends_cost_is_reported():
    config = AudioPipelineConfig()
    sender, plain = SimulatedSender(config), SimulatedSender(config)
    verse = Reference("John", 3, 16, confidence="high")
    sender.submit(changed(verse, confidence="low"))
    sender.submit(Reference("Romans", 5, 1))
    plain.submit(verse)
    result = Result("synthetic", 0.0)
    compare_delivery(result, sender, plain, 0, 0.0)
    assert len(result.lost) == len(result.order) == 1


def test_a_slow_thread_skips_replaced_snapshots_and_delays_the_final():
    result = _replay([_utterance(JOHN)], {}, rates=(1.0, 0.1, 0.0))
    # Passes of about 1, 2 and 3 s, back to back from 1 s to 7 s: the fourth snapshot is
    # dropped at the close (5 s), and the final waits for the third pass.
    assert result.passes == 3
    assert result.waits == [pytest.approx(2.0, abs=0.1)]
    summary = summarize([result])
    assert summary["wait_p95"] == summary["wait_max"] == pytest.approx(2.0, abs=0.1)
    assert summary["busy"] == pytest.approx((0.99 + 1.98 + 2.97 + 0.5) / 5.0, abs=0.01)


def test_the_rest_after_a_pass_thins_the_passes_but_not_the_final():
    result = _replay([_utterance(JOHN)], {}, rates=(0.5, 0.1, 0.0), rest=4.0)
    assert result.passes == 2
    assert result.waits == [0.0]


def test_in_a_pause_the_last_pass_is_enough():
    item = _utterance(JOHN, passes=3)
    item.snapshots.append((3.4, [FRAME] * 99, True))
    result = _replay([item], {99: JOHN}, rates=(0.1, 0.1, 0.0))
    [sent] = result.sent
    assert (sent.kind, sent.t_s) == ("early", 3.4)
    assert result.passes == 3  # what it heard is not transcribed again


def test_the_replay_holds_a_range_still_being_said():
    start = "Evangelija pagal Joną 3 skyrius nuo 16"
    whole = f"{start} iki 18 eilutės"
    result = _replay([_utterance(whole)], {33: start, 66: start, 99: whole, 132: whole})
    assert [(s.kind, s.t_s) for s in result.sent] == [("early", 4.0)]


@pytest.mark.parametrize(("pause_s", "paused"), [(0.3, [False, True]), (0.0, [False, False])])
def test_a_pause_gets_its_own_snapshot_as_live(monkeypatch, pause_s, paused):
    loud = b"\x01" * len(FRAME)
    vad = SimpleNamespace(is_speech=lambda frame: frame == loud)
    monkeypatch.setattr(early_bench, "make_vad", lambda config: vad)
    monkeypatch.setattr(early_bench, "final_transcription", lambda unit: Transcription("", 0.0))
    config = AudioPipelineConfig(stt_engine="kmynas", early_pause_s=pause_s)
    cached = {"transcripts": [(1.8, "")], "units": [[]]}
    [item] = early_bench.utterances(loud * 40 + FRAME * 20, 0, 60, config, cached)
    assert [flag for _, _, flag in item.snapshots] == paused


def test_the_replay_holds_a_number_cut_by_a_pause():
    start = "Romiečiams aštuntas skyrius dvidešimt"
    item = _utterance(f"{start} aštunta eilutė", passes=1)
    item.snapshots.append((1.4, [FRAME] * 33, True))
    assert [s.kind for s in _replay([item], {33: start}).sent] == ["final"]


def test_a_verse_waiting_to_be_agreed_on_skips_the_rest():
    result = _replay([_utterance(JOHN)], {33: JOHN, 66: JOHN}, rates=(0.5, 0.1, 0.0), rest=4.0)
    assert [s.t_s for s in result.sent if s.kind == "early"] == [2.99]


def test_lag_is_measured_from_when_the_gold_reference_was_said():
    gold = [GoldItem("synthetic", 1.0, 2.0, JOHN, "John", 3, 16, None)]
    summary = summarize([_replay([_utterance(JOHN)], {66: JOHN, 99: JOHN}, gold=gold)])
    assert (summary["lag_off"], summary["lag_on"]) == (3.5, 1.0)


def test_a_verse_the_second_model_does_not_hear_waits_for_the_final():
    heard = {66: JOHN, 99: JOHN}
    alone = _replay([_utterance(JOHN)], heard, check={99: "nieko"})
    both = _replay([_utterance(JOHN)], heard, check={99: JOHN})
    assert [s.kind for s in alone.sent] == ["final"]
    assert [s.kind for s in both.sent] == ["early"]
    assert alone.checks == both.checks == 1
