"""Builds a BibleLiveAudioProcessor for tests without running its constructor.

The constructor loads a Whisper model, opens the VAD and builds the senders, which
tests do not need. ``make_processor`` sets every attribute ``__init__`` sets, to the
value ``__init__`` gives for a default config, except the models, the audio capture,
and the senders and heartbeat that run threads. Those are ``None`` unless a test
passes a fake.
"""

import threading
import time
from queue import Queue
from typing import Any

from audio.capture_supervisor import CaptureSupervisor
from audio.config import AudioPipelineConfig
from audio.detector import UtteranceDetector
from audio.early import EarlyReferences
from audio.metrics import PipelineMetrics
from audio.partials import PartialMailbox, PartialScheduler, PartialTranscript, PassPacer
from audio.pipeline import BibleLiveAudioProcessor, early_references_on, pause_frames
from audio.segmenter import FRAME_DURATION_MS, Segmenter
from audio.stt_gguf import engine_models


def make_processor(**overrides: Any) -> BibleLiveAudioProcessor:
    """A processor as ``__init__`` leaves it, with ``overrides`` (attribute names) applied.

    An unknown attribute name raises TypeError, so a misspelt one cannot pass silently.
    A test reassigning ``proc.config`` or ``proc.metrics`` after ``make_processor``
    must rebuild ``proc.capture_supervisor`` to use the new objects.
    """
    config = overrides.get("config") or AudioPipelineConfig()
    early_on = early_references_on(config)
    schedule = accumulator = None
    if early_on:
        schedule, accumulator = (
            PartialScheduler.for_early_references(config),
            PartialTranscript("grow"),
        )
    elif config.partial_transcripts:
        schedule, accumulator = (
            PartialScheduler.from_config(config),
            PartialTranscript(config.partial_mode),
        )
    defaults: dict[str, Any] = {
        "config": config,
        # Never the developer's real database: a test that needs one passes its own.
        "bible_db_path": "/nonexistent/biblelive-test.sqlite",
        "verse_text_db_path": None,
        "user_bible_dir": None,
        "server_url": "http://localhost:8000",
        # Not built: models, audio capture, and the senders and heartbeat that run threads.
        "audio_capture": None,
        "vad": None,
        "stt": None,
        "sender": None,
        "transcript_sender": None,
        "heartbeat": None,
        "level_sender": None,
        "control_server": None,
        "vad_thread": None,
        "transcription_thread": None,
        "_stt_models": engine_models(config.stt_engine),
        "vad_queue": Queue(maxsize=config.vad_queue_maxsize),
        "is_running": False,
        "frame_duration_ms": FRAME_DURATION_MS,
        "_frame_duration_s": FRAME_DURATION_MS / 1000,
        # Without a VAD, the segmenter hears silence.
        "segmenter": Segmenter.from_config(lambda frame: False, config),
        "metrics": PipelineMetrics(),
        "last_metrics_log": time.time(),
        "_early": EarlyReferences() if early_on else None,
        "_pass_pacer": PassPacer(config.early_rest) if early_on else None,
        "_last_snapshot": (0, 0),
        "_pause_frames": pause_frames(config) if early_on else 0,
        "_last_pass": None,
        "_final_utterances": {},
        "_partial_schedule": schedule,
        "_partial_mailbox": PartialMailbox(),
        "_partial_transcript": accumulator,
        "_utterance_seq": 0,
        "_local": threading.local(),
        "_capture_language": config.language,
        "_pending_language": None,
        "_pending_language_lock": threading.Lock(),
        "capture_supervisor": None,  # Wired below, after overrides.
        "_consecutive_transcription_errors": 0,
        "_consecutive_utterance_failures": 0,
        "_parser_issues": [],
        "session_log": None,
    }
    unknown = overrides.keys() - defaults.keys()
    if unknown:
        raise TypeError(f"make_processor() got unknown attributes: {', '.join(sorted(unknown))}")
    proc = BibleLiveAudioProcessor.__new__(BibleLiveAudioProcessor)
    for name, value in {**defaults, **overrides}.items():
        setattr(proc, name, value)
    if proc.capture_supervisor is None:
        proc.capture_supervisor = CaptureSupervisor(
            proc.config,
            proc.metrics,
            lambda: proc.audio_capture,
            lambda: proc.is_running,
            lambda: proc.session_log,
        )
    # An empty detector lets tests inject parsers without opening a database.
    # The transcription thread replaces it with the fully initialized detector.
    if not hasattr(proc._local, "detector"):
        proc._local.detector = UtteranceDetector([], languages=(), metrics=proc.metrics)
    return proc
