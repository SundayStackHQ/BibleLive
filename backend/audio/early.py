"""Early references: report a verse while the speaker is still talking.

An utterance closes after 1.5 s of silence, or at 8 to 12 s of steady speech, and only
then is its reference detected. With early references on, the utterance still being
spoken is transcribed again and again, whole, and a verse that two passes in a row
both report is sent at once.

The utterance's own final transcript stays the authority: it is transcribed and parsed
exactly as before, reports whatever was not sent early, and is the only thing that moves
the parser's context (a pass is parsed on a throwaway copy, ``StreamingParser.peek``).

One pass is not enough. A number still being spoken reads as a smaller one ("dvidešimt"
of "dvidešimt antra"), and a range as its first verse; on three services, sending on the
first pass gave about 10 wrong or cut references in 51, two passes gave none.

Two passes half a second apart still agree on the first verse of a range said slowly. So
a single verse also waits while the text stops where a range could go on ("nuo 5", "16 ir";
``ReferenceParser.range_may_follow``).

In a pause no new audio comes for a second pass to agree on, and the speaker has most likely
finished the number. So a snapshot taken ``early_pause_s`` into it needs no second pass. Two
things still wait through the pause: a range already announced ("nuo 5", "5 iki"), and a
number one more word can change ("dvidešimt ... antra"; ``ReferenceParser.number_may_grow``).

Order matters too: with auto-approve on, the last verse sent is the one on screen. So a
verse is never sent early while one spoken before it still waits for the final.

Pure bookkeeping, shared by the live pipeline and ``benchmarks/early_reference_bench.py``:
no threads or clocks. The transcription thread owns it.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import dropwhile, takewhile
from typing import Protocol

from core.verse_parser import Reference

from .ensemble import CONFIDENCE_RANK, merge_agreement, reference_key

# Consecutive passes that must report the same verse before it is sent.
AGREEING_PASSES = 2
# In two-model mode, how many times per utterance the second model is asked to confirm a
# verse. Each try costs a pass of that model; a verse it still does not hear waits for
# the final, which reports it as "low".
MAX_CONFIRM_TRIES = 2


class EarlyReferences:
    """What the passes over one open utterance agreed on, and what was sent of it.

    Per pass, in order: :meth:`agreed`, then for each verse returned :meth:`mark_sent`,
    :meth:`mark_unconfirmed` or :meth:`leave_to_final`. When the utterance's final
    arrives, :meth:`close`. A new utterance number starts afresh.
    """

    def __init__(self, passes: int = AGREEING_PASSES):
        if passes < 1:
            raise ValueError(f"passes must be >= 1, got {passes}")
        self.passes = passes
        self._utterance: int | None = None
        self._streak: dict[tuple, int] = {}  # verse -> passes in a row that reported it
        self._tries: dict[tuple, int] = {}  # verse -> failed confirmations
        self._missed_at: dict[tuple, int] = {}  # verse -> frames the last failed one heard
        self._sent: dict[tuple, Reference] = {}

    def _sync(self, utterance: int) -> None:
        if utterance != self._utterance:
            self._utterance = utterance
            self._streak = {}
            self._tries = {}
            self._missed_at = {}
            self._sent = {}

    def agreed(
        self,
        utterance: int,
        references: Sequence[Reference],
        *,
        range_may_follow: bool = False,
        number_may_grow: bool = False,
        paused: bool = False,
        frames: int | None = None,
    ) -> list[Reference]:
        """Record one pass's verses, in spoken order; return those now ready to send.

        ``range_may_follow``: the pass stops where its last verse could become a range, so
        that one waits. ``number_may_grow``: it stops inside a number, so its last verse or
        range waits. ``paused``: the speaker has stopped, so this pass is enough.
        ``frames``: how much audio it heard; a verse the second model missed in exactly that
        audio is not offered again.

        The first verse that is neither sent nor ready ends the list: those after it wait,
        so that none overtakes it. A pass that heard nothing usable is recorded too (no
        references): it breaks the run, since the passes around it are not consecutive.
        """
        self._sync(utterance)
        found = {reference_key(ref): ref for ref in references}
        self._streak = {key: self._streak.get(key, 0) + 1 for key in found}
        needed = 1 if paused else self.passes
        open_key = next(reversed(found), None) if range_may_follow or number_may_grow else None
        ready: list[Reference] = []
        for key, ref in found.items():
            if key in self._sent:
                if ready:  # now heard before a verse already sent: too late to go first
                    return []
                continue
            if self._streak[key] < needed or self._tries.get(key, 0) >= MAX_CONFIRM_TRIES:
                break
            if key == open_key and (number_may_grow or ref.verse_end is None):
                break
            if frames is not None and self._missed_at.get(key) == frames:
                break
            ready.append(ref)
        return ready

    def waiting(self) -> bool:
        """Whether the last pass heard a verse that another pass could still get sent."""
        unsent = list(dropwhile(lambda key: key in self._sent, self._streak))
        # As in agreed(): one given up on, or heard before one already sent, blocks the rest.
        return (
            bool(unsent)
            and self._tries.get(unsent[0], 0) < MAX_CONFIRM_TRIES
            and not any(key in self._sent for key in unsent)
        )

    def mark_sent(self, ref: Reference) -> None:
        self._sent[reference_key(ref)] = ref

    def mark_unconfirmed(self, ref: Reference, frames: int | None = None) -> None:
        key = reference_key(ref)
        self._tries[key] = self._tries.get(key, 0) + 1
        if frames is not None:
            self._missed_at[key] = frames

    def leave_to_final(self, ref: Reference) -> None:
        """Do not offer ``ref`` again: the sender refused it, as a recent duplicate."""
        self._tries[reference_key(ref)] = MAX_CONFIRM_TRIES

    def close(self, utterance: int | None) -> dict[tuple, Reference]:
        """What was sent early for ``utterance``, now that its final is here."""
        if utterance is None or utterance != self._utterance:
            return {}
        sent = self._sent
        self._utterance = None
        self._streak = {}
        return sent


def confirm(candidates: Sequence[Reference], alternate: Sequence[Reference]) -> list[Reference]:
    """The leading ``candidates`` the second model reports too, with a final's confidence.

    Two-model mode marks a verse only one model found "low", so auto-approve never shows
    it unseen. An early verse is held to more: it is sent only once both models report
    exactly the same one, and otherwise waits for the final, as do those after it.
    """
    heard = {reference_key(ref): ref for ref in alternate}
    both = list(takewhile(lambda ref: reference_key(ref) in heard, candidates))
    # Neither decode was shaky (``UtteranceDetector.peek`` reports nothing for one).
    return merge_agreement(both, [heard[reference_key(ref)] for ref in both], promote_inferred=True)


def outranks(ref: Reference, sent: Reference) -> bool:
    """Whether the final is surer of a verse than the early one that was sent.

    Such a verse is sent again: auto-approve may have passed over the early one.
    """
    return CONFIDENCE_RANK.get(ref.confidence, 0) > CONFIDENCE_RANK.get(sent.confidence, 0)


class Sender(Protocol):
    """What :func:`send_final` needs of ``ReferenceSender``."""

    def submit(self, ref: Reference) -> bool: ...

    def renew(self, ref: Reference) -> None: ...

    def forget(self, ref: Reference) -> None: ...


def send_final(
    references: Sequence[Reference], sent_early: dict[tuple, Reference], sender: Sender
) -> None:
    """Send a final's references, except those already sent early.

    What it sends now arrives after them, though it may have been spoken before them (a
    range whose passes read only its first verse, or a verse the final is surer of). If
    the last one spoken is then no longer the last one sent, it is sent once more.
    """
    overtaken = skipped = False
    for ref in references:
        early = sent_early.get(reference_key(ref))
        skipped = early is not None and not outranks(ref, early)
        if skipped:
            sender.renew(ref)
            continue
        if early is not None:
            sender.forget(ref)
        overtaken = sender.submit(ref) or overtaken
    if overtaken and skipped:
        sender.forget(references[-1])
        sender.submit(references[-1])
