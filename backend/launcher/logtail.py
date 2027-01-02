"""Read newly appended child-process log lines on demand."""

import os
import re
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

from .i18n import t

# CSI (including uvicorn's colours) and OSC terminal escape sequences.
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_LEVEL = r"DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL|FATAL|TRACE"
_AUDIO = re.compile(
    rf"^\d{{4}}-\d{{2}}-\d{{2}} (?P<time>\d{{2}}:\d{{2}}:\d{{2}})[,.]\d+ - (?P<level>{_LEVEL}) - "
)
_PREFIX = re.compile(rf"^(?P<level>{_LEVEL})(?::\s|\s+(?=[^\s:]+:\s))")
_HEADER = re.compile(r"^=== \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ")


_AUDIO_LOGGER = re.compile(r"^audio(?:\.\w+)* - ")
_ACCESS = re.compile(
    r'^\S+ - "(?P<method>[A-Z]+) (?P<path>/[^?\s"]*)(?:\?[^"\s]*)? HTTP/[\d.]+" '
    r"(?P<status>\d{3})\b"
)
_ROUTINE_REQUESTS = {
    ("GET", "/api/pipeline/status"),
    ("POST", "/api/pipeline/heartbeat"),
    ("POST", "/api/transcript"),
}
_ALLOCATION = re.compile(
    r"ggml_backend_sched_split_inputs_grow: increasing split inputs capacity from \d+ to \d+"
    r"|canary kv_cache: allocated [\d.]+ MB(?: \([^)]*\))*"
)
# The steps around each transcription and the periodic statistics. The transcription itself,
# and input that dropped audio, stay visible.
_ROUTINE_AUDIO = re.compile(
    r"audio\.metrics - "
    r"|audio\.pipeline - (?:Voice activity detected|Utterance ended \(|Processing utterance \()"
    r"|audio\.capture - Audio input active: .*\bdropped=0\)"
    r"|faster_whisper - Processing audio with duration "
)
# Python prints an exception without a level: indented lines, then "SomeError: message".
_TRACEBACK = re.compile(r"\s*(?:\+ )?(?:Exception Group )?Traceback \(most recent call last\):")
_CHAINED = re.compile(
    r"(?:During handling of the above exception|The above exception was the direct cause)\b"
)


def _console_level(source: str, level: str, text: str) -> str:
    """Only reclassify routine output, never downgrade an explicit warning or error.

    ``text`` still starts with the logger's name when the line has one.
    """
    if level in {"WARNING", "ERROR"}:
        return level
    if source == "audio" and (_ALLOCATION.fullmatch(text) or _ROUTINE_AUDIO.match(text)):
        return "DEBUG"
    if source == "server" and (request := _ACCESS.match(text)):
        status = int(request["status"])
        if 500 <= status < 600:
            return "ERROR"
        if 400 <= status < 500:
            return "WARNING"
        if 200 <= status < 300 and (request["method"], request["path"]) in _ROUTINE_REQUESTS:
            return "DEBUG"
    return level


class LogLine(TypedDict):
    time: str
    source: str
    level: str
    text: str


class LogBuffer:
    def __init__(self, clock: Callable[[], float] = time.time, limit: int = 500) -> None:
        self._clock = clock
        self._lines: deque[LogLine] = deque(maxlen=limit)
        self._skipped = 0

    def append(self, source: str, level: str, text: str, stamp: str | None = None) -> None:
        if len(self._lines) == self._lines.maxlen:
            self._skipped += 1
        self._lines.append(
            LogLine(
                time=stamp or time.strftime("%H:%M:%S", time.localtime(self._clock())),
                source=source,
                level=level,
                text=text,
            )
        )

    def drain(self) -> list[LogLine]:
        lines = list(self._lines)
        self._lines.clear()
        if self._skipped:
            skipped, self._skipped = self._skipped, 0
            self.append("launcher", "WARNING", t("log.lines_skipped", count=skipped))
            lines.append(self._lines.pop())
        return lines


class _FileTail:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._identity: tuple[int, int] | None = None
        self._offset = 0
        self._partial = b""
        self._previous = "INFO"  # level of the last line
        self._traceback: str | None = None  # level of the exception being printed
        try:
            stat = path.stat()
        except OSError:
            pass
        else:
            self._identity = (stat.st_dev, stat.st_ino)
            self._offset = stat.st_size

    def read(self, buffer: LogBuffer) -> None:
        try:
            with self._path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                identity = (stat.st_dev, stat.st_ino)
                if self._identity != identity or stat.st_size < self._offset:
                    self._identity = identity
                    self._offset = 0
                    self._partial = b""
                    self._previous = "INFO"
                    self._traceback = None
                stream.seek(self._offset)
                for raw in stream:
                    self._offset += len(raw)
                    if self._partial:
                        raw = self._partial + raw
                        self._partial = b""
                    if not raw.endswith(b"\n"):
                        self._partial = raw
                        break
                    text = _ANSI.sub("", raw.decode("utf-8", errors="replace")).rstrip("\r\n")
                    if not text:
                        continue
                    if _HEADER.match(text):
                        self._previous = "INFO"
                        self._traceback = None
                        continue
                    audio = _AUDIO.match(text)
                    match = audio or _PREFIX.match(text)
                    level = match["level"] if match else "INFO"
                    level = {
                        "WARN": "WARNING",
                        "CRITICAL": "ERROR",
                        "FATAL": "ERROR",
                        "TRACE": "DEBUG",
                    }.get(level, level)
                    if match:
                        # Keep named logger context (e.g. "uvicorn.error: ...") but drop
                        # the severity already shown in the console's level column.
                        text = text[match.end() :].lstrip()
                        self._traceback = None
                    source = self._path.stem
                    if match:
                        level = _console_level(source, level, text)
                    else:
                        level = self._exception_level(text) or _console_level(source, level, text)
                    self._previous = level
                    if audio and source == "audio":
                        text = _AUDIO_LOGGER.sub("", text)
                    buffer.append(source, level, text, audio["time"] if audio else None)
        except OSError:
            # The child may have yet to create the file, or be rotating it.
            pass

    def _exception_level(self, text: str) -> str | None:
        """The level of a printed exception's line, or None for any other line.

        One logged with a warning keeps that level; one on its own ended the program.
        """
        if _TRACEBACK.match(text) or _CHAINED.match(text):
            if self._traceback is None:
                self._traceback = "WARNING" if self._previous == "WARNING" else "ERROR"
            return self._traceback
        level = self._traceback
        if not text[0].isspace():
            self._traceback = None  # "SomeError: message" is the last line
        return level


class LogTail:
    def __init__(self, directory: Path, buffer: LogBuffer) -> None:
        self._buffer = buffer
        self._files = [_FileTail(directory / f"{source}.log") for source in ("server", "audio")]

    def read(self) -> None:
        for file in self._files:
            file.read(self._buffer)

    def stop(self) -> None:
        self.read()
        self._files.clear()
