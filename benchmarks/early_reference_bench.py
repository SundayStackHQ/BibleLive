"""Early-reference benchmark: how much sooner a verse is sent, and how often it is wrong.

Replays the corpus through the live early-reference code (``audio/early.py``, the pass
schedule and pacing of ``audio/partials.py``, ``UtteranceDetector.peek``) on a simulated
clock with one transcription thread, and compares what was sent early with what the
utterances' finals report.

- Finals come from the feed cache of ``run_benchmark.py --mode offline`` with the same
  settings (run that first; it also shows that finals are unchanged). They are never
  transcribed here.
- Passes are transcribed for real, with the live engine, and cached by their audio under
  ``<cache-dir>/early-passes`` (Kmynas) and ``early-passes-canary`` (the two-model check).
- A final costs ``--final-rtf`` x its audio seconds; a pass ``--pass-rtf``; a second-model
  check ``--check-rtf``. A pass takes the newest snapshot, never preempts, and rests after
  unless a verse waits to be agreed on; one taken in a pause does not wait for the rest.
  A final never waits for a rest, only for a pass already running.

Columns: ``spoken`` = verses the finals report (chapter-only ones and ones picked from the
words read aloud are never early); ``early`` = those sent early; ``saved`` = seconds sooner
than without early references, median over the early ones and over all; ``later`` = verses
the next utterance's final reports instead; ``cut`` = sent early with another verse end
than the final; ``wrong`` = reported by no final nearby; ``resent`` = sent again because the
final was surer; ``gold`` = early ones matching a gold reference; ``busy`` = share of the
service the thread worked; ``wait`` = how long finals waited behind a pass, p95 and max.
``cut`` and ``wrong`` ones are listed: read them before calling a change good.
``lag_off`` / ``lag_on`` = median seconds from a gold reference's end to its arrival, without
and with early references. Gold times are approximate (a lag can be negative), so compare
the two; unlike ``saved`` they also show how late a verse is when its final comes at once.
A range that was ``cut`` counts from when its first verse was sent.

What reaches the server is replayed too, through the live sender's dedup window, with and
without early references: ``lost`` = sent without them but not, as surely, with them;
``order`` = utterances after which the last verse sent (with auto-approve, the one on screen)
is not the same; ``extra`` = more references sent in total. ``lost`` and ``order`` are listed.

Usage (the CPU tier; for the GPU tier add ``--canary-model`` and use its rates):
  python benchmarks/early_reference_bench.py --stt kmynas --device cpu --model large-v3-turbo \\
      --kmynas-model <kmynas .gguf> --audio-dir bench_audio --cache-dir results/.bench-cache \\
      --pass-rtf 0.062 --final-rtf 0.062 --out results/early/<name>.json
"""

from __future__ import annotations

import argparse
import io
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

import benchmarks.run_benchmark as bench  # noqa: E402
from audio.cli import (  # noqa: E402
    add_partial_arguments,
    add_tuning_arguments,
    apply_tuning_arguments,
)
from audio.config import AudioPipelineConfig  # noqa: E402
from audio.detector import UtteranceDetector  # noqa: E402
from audio.early import EarlyReferences, confirm, outranks, send_final  # noqa: E402
from audio.ensemble import CONFIDENCE_RANK, reference_key  # noqa: E402
from audio.metrics import PipelineMetrics  # noqa: E402
from audio.partials import PartialScheduler, PassPacer  # noqa: E402
from audio.pipeline import pause_frames  # noqa: E402
from audio.segmenter import FRAME_DURATION_MS, Segmenter  # noqa: E402
from audio.sender import ReferenceSender  # noqa: E402
from audio.stt import Transcription  # noqa: E402
from benchmarks.follow_along_bench import (  # noqa: E402
    BYTES_PER_FRAME,
    DEFAULT_CORPUS,
    FRAME_S,
    NONE_TEXT,
    PartialTexts,
    frame_bounds,
    load_corpus,
    load_pcm,
    make_vad,
    percentile,
)
from core.bible_lookup import BibleLookup  # noqa: E402
from core.verse_parser import Reference  # noqa: E402
from core.verse_text import VerseTextIndex  # noqa: E402

# (text, confident) of some audio.
Transcribe = Callable[[bytes], tuple[str | None, bool]]
GOLD_TOLERANCE_S = 30.0


@dataclass
class Utterance:
    """A closed utterance: its snapshots (time, frames so far, paused) and its final."""

    start_s: float
    close_s: float
    audio_s: float
    snapshots: list[tuple[float, list[bytes], bool]]  # the flag: taken in a pause
    final: Transcription


@dataclass
class Sent:
    """A verse sent early, or (``kind`` "final") one only its final sent."""

    kind: str  # early, later, cut, wrong or final
    reference: str
    key: tuple
    t_s: float
    confidence: str
    saved_s: float | None = None
    resent: bool = False
    gold: bool = False
    final_text: str = ""


@dataclass
class Result:
    record_id: str
    span_s: float  # first utterance start to last close
    sent: list[Sent] = field(default_factory=list)
    waits: list[float] = field(default_factory=list)
    busy_s: float = 0.0
    passes: int = 0
    checks: int = 0
    extra: int = 0
    lags: list[tuple[float | None, float | None]] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    order: list[str] = field(default_factory=list)


class SimulatedSender(ReferenceSender):
    """The live sender's dedup on the simulated clock; keeps what it would send."""

    def __init__(self, config: AudioPipelineConfig):
        super().__init__("http://unused", config, PipelineMetrics())
        self.now = 0.0
        self.delivered: list[tuple[float, Reference]] = []

    def _now(self) -> float:
        return self.now

    def submit(self, ref: Reference) -> bool:
        if self._skip_duplicate(ref):
            return False
        self.delivered.append((self.now, ref))
        return True


def gold_lag(gold: bench.GoldItem, sender: SimulatedSender) -> float | None:
    """Seconds from the end of ``gold`` to when its first verse was sent; None if it was not."""
    verse = (gold.book, gold.chapter, gold.verse_start)
    for t_s, ref in sender.delivered:
        lag = t_s - gold.t_end_s
        if (ref.book, ref.chapter, ref.verse_start) == verse and abs(lag) <= GOLD_TOLERANCE_S:
            return lag
    return None


def compare_delivery(
    result: Result, sender: SimulatedSender, plain: SimulatedSender, before: int, start_s: float
) -> None:
    """After an utterance's final: what early references cost in delivery, if anything.

    ``before`` is how many references ``plain`` had sent when the utterance began.
    """
    # Early references move a send earlier, so a repeat the window now absorbs counts as
    # sent if it went out within the window before this utterance.
    since = start_s - sender.config.dedup_window_seconds
    for t_s, ref in plain.delivered[before:]:
        if not any(
            reference_key(other) == reference_key(ref)
            and sent_s >= since
            and CONFIDENCE_RANK.get(other.confidence, 0) >= CONFIDENCE_RANK.get(ref.confidence, 0)
            for sent_s, other in sender.delivered
        ):
            result.lost.append(f"@{t_s:.1f} {ref} [{ref.confidence}]")
    if plain.delivered[before:]:
        last, plain_last = sender.delivered[-1:], plain.delivered[-1][1]
        if not last or reference_key(last[0][1]) != reference_key(plain_last):
            result.order.append(f"@{plain.now:.1f} {last[0][1] if last else '-'} != {plain_last}")


def final_transcription(unit: list[Any]) -> Transcription:
    """The cached final as the live engine returned it."""
    feed = bench.feeds_from_cache(unit)[0]
    alternate = (
        Transcription(feed[4], 0.0, low_confidence_reason=feed[5] or None)
        if len(feed) > 5
        else None
    )
    low = feed[3] if len(feed) > 3 else None
    return Transcription(feed[1], 0.0, low_confidence_reason=low or None, alternate=alternate)


def utterances(
    pcm: bytes, first: int, last: int, config: AudioPipelineConfig, cached: dict[str, Any]
) -> list[Utterance]:
    """Segment the recording as live does, pairing each closed utterance with its final."""
    segmenter = Segmenter.from_config(make_vad(config).is_speech, config)
    scheduler = PartialScheduler.for_early_references(config)
    transcripts, units = iter(cached["transcripts"]), iter(cached["units"])
    out: list[Utterance] = []
    snapshots: list[tuple[float, list[bytes], bool]] = []
    pause = pause_frames(config)
    start_s, audio_t = 0.0, first * FRAME_S

    def close(event: Any, close_s: float, end_s: float) -> None:
        if event.kind != "end":
            return
        cached_end, text = next(transcripts)
        if abs(float(cached_end) - end_s) > 0.05:
            raise SystemExit(
                f"an utterance ends at {end_s:.2f} s, in the cache at {cached_end:.2f} s: the "
                "segmentation differs from the cached run"
            )
        final = Transcription(None, 0.0) if text == NONE_TEXT else final_transcription(next(units))
        out.append(Utterance(start_s, close_s, len(event.frames) * FRAME_S, list(snapshots), final))

    for i in range(first, last):
        audio_t += FRAME_DURATION_MS / 1000.0
        event = segmenter.push(pcm[i * BYTES_PER_FRAME : (i + 1) * BYTES_PER_FRAME])
        if event is not None and event.kind == "start":
            start_s = audio_t - event.onset_frames * FRAME_S
            snapshots = []
        elif event is not None:
            close(event, audio_t, audio_t - event.trailing_silent_frames * FRAME_S)
        due = scheduler.due(segmenter, event)
        # As pipeline._offer_partial: one a moment into a pause, others only with new audio.
        if pause and event is None and segmenter.in_utterance and segmenter.silent_frames == pause:
            snapshots.append((audio_t, list(segmenter.speech_frames), True))
        elif due and (not snapshots or len(segmenter.speech_frames) > len(snapshots[-1][1])):
            snapshots.append((audio_t, list(segmenter.speech_frames), False))
    event = segmenter.flush()
    if event is not None:
        close(event, last * FRAME_S, last * FRAME_S)
    return out


def replay(
    record_id: str,
    items: Sequence[Utterance],
    detector: UtteranceDetector,
    language: str,
    transcribe: Transcribe,
    check: Transcribe | None,
    config: AudioPipelineConfig,
    rates: tuple[float, float, float],
    gold: Sequence[bench.GoldItem] = (),
) -> Result:
    """One recording on the simulated clock; ``rates`` are pass, final and check rtf."""
    pass_rtf, final_rtf, check_rtf = rates
    result = Result(record_id, items[-1].close_s - items[0].start_s if items else 0.0)
    early, pacer = EarlyReferences(), PassPacer(config.early_rest)
    free = plain_free = ready_at = float("-inf")
    sender, plain = SimulatedSender(config), SimulatedSender(config)
    sent_by_utterance: list[dict[tuple, tuple[float, Reference]]] = []
    finals: list[tuple[float, list[Reference]]] = []  # (arrival without early, references)

    def run(audio: bytes, call: Transcribe) -> Transcription:
        text, confident = call(audio)
        return Transcription(text, 0.0, None if confident else "not confident")

    for number, item in enumerate(items):
        detector.select_parser(language)
        times: dict[tuple, tuple[float, Reference]] = {}
        last: tuple[int, Transcription] | None = None  # the last pass: frames, what it heard
        for i, (due, frames, paused) in enumerate(item.snapshots):
            begin = max(due, free) if paused else max(due, free, ready_at)
            newer = item.snapshots[i + 1][0] if i + 1 < len(item.snapshots) else float("inf")
            if begin >= newer or begin >= item.close_s:
                continue  # replaced in the mailbox by a newer one, or dropped at the close
            audio = b"".join(frames)
            audio_s = len(frames) * FRAME_S
            if audio_s < 0.5:
                continue  # the speech models skip such audio
            if paused and last is not None and last[0] == len(frames):
                heard, free = last[1], begin  # the last pass already heard all of it
            else:
                heard = run(audio, transcribe)
                last = (len(frames), heard)
                free = begin + pass_rtf * audio_s
                result.passes += 1
            ready = early.agreed(
                number,
                detector.peek(heard, language, item.start_s),
                range_may_follow=detector.range_may_follow(heard, language, paused),
                number_may_grow=detector.number_may_grow(heard, language),
                paused=paused,
                frames=len(frames),
            )
            if ready and check is not None:
                if free >= item.close_s:
                    ready = []  # the final is waiting: it comes first
                else:
                    second = run(audio, check)
                    free += check_rtf * audio_s
                    result.checks += 1
                    both = confirm(
                        ready, detector.peek(second, language, item.start_s, alternate=True)
                    )
                    if len(both) < len(ready):
                        early.mark_unconfirmed(ready[len(both)], len(frames))
                    ready = both
            sender.now = free
            for ref in ready:
                if not sender.submit(ref):
                    early.leave_to_final(ref)
                    break
                early.mark_sent(ref)
                times[reference_key(ref)] = (free, ref)
            result.busy_s += free - begin
            ready_at = float("-inf") if early.waiting() else pacer.ran(begin, free)
        sent_early = early.close(number)
        sent_by_utterance.append(times)

        cost = final_rtf * item.audio_s
        begin = max(item.close_s, free)
        result.waits.append(begin - max(item.close_s, plain_free))
        free = begin + cost
        plain_free = max(item.close_s, plain_free) + cost
        result.busy_s += cost
        found = detector.detect(item.final, language, item.start_s).references or []
        before = len(plain.delivered)
        sender.now, plain.now = free, plain_free
        send_final(found, sent_early, sender)
        send_final(found, {}, plain)
        compare_delivery(result, sender, plain, before, item.start_s)
        finals.append((plain_free, [r for r in found if r.verse_start is not None]))

    result.extra = len(sender.delivered) - len(plain.delivered)
    result.lags = [(gold_lag(g, plain), gold_lag(g, sender)) for g in gold]

    for number, times in enumerate(sent_by_utterance):
        arrival, found = finals[number]
        own = {reference_key(r): r for r in found}
        following = {reference_key(r) for _, refs in finals[number + 1 : number + 2] for r in refs}
        text = items[number].final.text or ""
        for key, (t_s, ref) in times.items():
            if key in own:
                kind = "early"
            elif key in following:
                kind = "later"
            elif any(key[:3] == other[:3] for other in own.keys() | following):
                kind = "cut"
            else:
                kind = "wrong"
            result.sent.append(
                Sent(
                    kind,
                    str(ref),
                    key,
                    round(t_s, 2),
                    ref.confidence,
                    saved_s=arrival - t_s if key in own else None,
                    resent=key in own and outranks(own[key], ref),
                    gold=any(
                        (g.book, g.chapter, g.verse_start) == key[:3]
                        and abs(g.t_end_s - t_s) <= GOLD_TOLERANCE_S
                        for g in gold
                    ),
                    final_text=text if kind in ("cut", "wrong") else "",
                )
            )
        for key, ref in own.items():
            if key not in times and not ref.from_text:
                # Later than without early references by what the final waited for a pass.
                late = -result.waits[number]
                result.sent.append(
                    Sent("final", str(ref), key, round(arrival, 2), ref.confidence, saved_s=late)
                )
    return result


def summarize(results: Sequence[Result]) -> dict[str, Any]:
    sent = [s for r in results for s in r.sent]
    kinds = Counter(s.kind for s in sent)
    early = [s.saved_s for s in sent if s.kind == "early" and s.saved_s is not None]
    every = [s.saved_s for s in sent if s.saved_s is not None]
    waits = [w for r in results for w in r.waits]
    span_s = sum(r.span_s for r in results)
    lags = [(off, on) for r in results for off, on in r.lags if off is not None and on is not None]
    return {
        "spoken": len(every),
        "early": kinds["early"],
        "saved_early_p50": round(statistics.median(early), 2) if early else None,
        "saved_all_p50": round(statistics.median(every), 2) if every else None,
        "lag_off": round(statistics.median(off for off, _ in lags), 2) if lags else None,
        "lag_on": round(statistics.median(on for _, on in lags), 2) if lags else None,
        "later": kinds["later"],
        "cut": kinds["cut"],
        "wrong": kinds["wrong"],
        "resent": sum(s.resent for s in sent),
        "lost": sum(len(r.lost) for r in results),
        "order": sum(len(r.order) for r in results),
        "extra": sum(r.extra for r in results),
        "gold": sum(s.gold for s in sent),
        "passes": sum(r.passes for r in results),
        "checks": sum(r.checks for r in results),
        "busy": round(sum(r.busy_s for r in results) / span_s, 3) if span_s else None,
        "wait_p95": round(percentile(waits, 95) or 0.0, 2),
        "wait_max": round(max(waits, default=0.0), 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--corpus", default=str(DEFAULT_CORPUS))
    ap.add_argument("--records", default=None, help="comma-separated subset of record ids")
    ap.add_argument("--audio-dir", required=True)
    ap.add_argument("--cache-dir", default="results/.bench-cache", help="feed cache (finals)")
    ap.add_argument("--bible-db", default=str(REPO_ROOT / "bible_data" / "biblelive.sqlite"))
    ap.add_argument("--verse-text-db", default=str(REPO_ROOT / "bible_data" / "bible_ltb.sqlite"))
    ap.add_argument("--context-ttl-s", type=float, default=600.0)
    ap.add_argument("--device", default=None, help="part of the cache key, as run_benchmark's")
    ap.add_argument("--model", default=None, help="Whisper model; part of the cache key")
    ap.add_argument("--pass-rtf", type=float, default=0.21, help="Kmynas, per audio second")
    ap.add_argument("--final-rtf", type=float, default=0.21, help="the whole engine")
    ap.add_argument("--check-rtf", type=float, default=0.06, help="Canary alone")
    add_tuning_arguments(ap)
    add_partial_arguments(ap)
    ap.add_argument("--out", required=True, help="JSON output; never overwritten")
    args = ap.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):  # Lithuanian text, on a Windows console too
        sys.stdout.reconfigure(encoding="utf-8")

    config = AudioPipelineConfig(control_enabled=False)
    config.whisper_device = args.device or config.whisper_device
    config.whisper_model = args.model or config.whisper_model
    apply_tuning_arguments(config, args)
    out = Path(args.out)
    problem = None
    if out.exists():
        problem = f"{out} exists; choose a new name (results are never overwritten)"
    elif config.stt_engine not in ("kmynas", "kmynas+canary"):
        problem = "early references need --stt kmynas or kmynas+canary"
    else:
        for path in (args.bible_db, args.verse_text_db):
            if not Path(path).is_file():
                problem = f"{path} not found (pass the main checkout's bible_data path)"
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        return 2
    two_models = config.stt_engine == "kmynas+canary"
    # make_parsers reads these, as run_benchmark.py's main sets them.
    bench._VERSE_TEXT = VerseTextIndex.from_sqlite(args.verse_text_db)
    bench._VALIDATOR = BibleLookup(args.bible_db, readonly=True).get_validator_hook()

    corpus = load_corpus(Path(args.corpus))
    if args.records:
        wanted = args.records.split(",")
        missing = set(wanted) - {entry.record_id for entry in corpus}
        if missing:
            print(f"error: not in {args.corpus}: {', '.join(sorted(missing))}", file=sys.stderr)
            return 2
        corpus = [entry for entry in corpus if entry.record_id in wanted]

    cache_dir, audio_dir = Path(args.cache_dir), Path(args.audio_dir)
    results: list[Result] = []
    for entry in corpus:
        manifest = bench.load_manifest(entry.manifest)
        rec_dict = next(r for r in manifest["recordings"] if r.get("id") == entry.record_id)
        rec = bench.Recording(**{k: rec_dict.get(k) for k in bench.Recording.__dataclass_fields__})
        gold = (
            bench.load_gold(entry.manifest.parent / rec.gold_file, rec.id) if rec.gold_file else []
        )
        audio_path = audio_dir / rec.file
        audio_sha = bench.verified_audio_sha(rec, audio_path)
        key = bench.offline_feed_key(
            rec, audio_sha, "offline", config, args.context_ttl_s, entry.t_range
        )
        cached = bench.read_feed_cache(bench.feed_cache_path(cache_dir, key))
        if cached is None or cached.get("key") != key:
            raise SystemExit(
                f"{rec.id}: no matching finals in {cache_dir}. Run run_benchmark.py --mode offline "
                "with the same --stt, --device, --model and --context-ttl-s first."
            )
        pcm = load_pcm(audio_path, audio_dir, cache_dir)
        first, last = frame_bounds(len(pcm) // BYTES_PER_FRAME, entry.t_range)
        detector, _ = bench.make_parsers(config, rec.language, args.context_ttl_s)
        assert isinstance(detector, UtteranceDetector)
        check = (
            PartialTexts(cache_dir / "early-passes-canary", rec, audio_sha, config, engine="canary")
            if two_models
            else None
        )
        started = time.time()
        result = replay(
            rec.id,
            utterances(pcm, first, last, config, cached),
            detector,
            rec.language,
            PartialTexts(cache_dir / "early-passes", rec, audio_sha, config),
            check,
            config,
            (args.pass_rtf, args.final_rtf, args.check_rtf),
            gold,
        )
        results.append(result)
        print(f"[done] {rec.id} ({time.time() - started:.0f}s): {summarize([result])}", flush=True)

    total = summarize(results)
    print(f"\nTOTAL {json.dumps(total)}")
    for r in results:
        for s in r.sent:
            if s.kind in ("cut", "wrong"):
                print(f"{s.kind}: {r.record_id} @{s.t_s} {s.reference} | {s.final_text[:200]}")
        for name, notes in (("lost", r.lost), ("order", r.order)):
            for note in notes:
                print(f"{name}: {r.record_id} {note}")
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "benchmark": "early_references",
        "version": 1,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "config": {k: v for k, v in vars(args).items() if k != "out"},
        "early": {
            name: getattr(config, name)
            for name in ("early_interval_s", "early_min_s", "early_rest", "early_pause_s")
        },
        "totals": total,
        "recordings": [
            {
                "record_id": r.record_id,
                **summarize([r]),
                "sent": [asdict(s) for s in r.sent],
                "lost_refs": r.lost,
                "order_changes": r.order,
            }
            for r in results
        ],
    }
    with out.open("x", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"results written: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
