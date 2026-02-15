"""
engine.py — Track-based playback engine with central timer.

Architecture:
  Timer ──── tick ───→ Track (piano)
       └─── tick ───→ Track (metronome)
       └─── tick ───→ Track (bass) ...

Timing model:
  TimeSignature  — e.g. 4/4 → 4 beats per bar, quarter note = 1 beat
  Bar            — container of N beats (defined by time signature)
  Beat           — one pulse at BPM rate; the Timer fires one TickMessage per beat
  Tick           — same as Beat in this implementation (1 tick = 1 beat)

Each Track runs in its own thread, receiving beat-tick messages from the Timer
via a queue. New looping tracks are bar-synchronized: they wait for the next
bar boundary before starting playback.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from queue import Queue, Empty
from typing import Optional

from scamp import Session


# ─── Time Signature ───────────────────────────────────────────────────────────

@dataclass
class TimeSignature:
    """Musical time signature."""
    beats_per_bar: int = 4      # numerator  (e.g. 4 in 4/4)
    beat_value: int = 4          # denominator (e.g. 4 = quarter note)

    def __str__(self) -> str:
        return f"{self.beats_per_bar}/{self.beat_value}"


# ─── Note / Event metadata ────────────────────────────────────────────────────

class NoteType(Enum):
    SINGLE = auto()
    CHORD = auto()
    REST = auto()      # pause — previous sustained notes keep sounding


@dataclass
class NotePosition:
    """Position of a note event within the arrangement."""
    bar: int = 0            # which bar (0-based)
    beat: float = 0.0       # beat offset within bar (0-based, can be fractional)

    def __str__(self) -> str:
        return f"bar {self.bar + 1}, beat {self.beat + 1:.1f}"


@dataclass
class NoteEvent:
    """A single playback event (note, chord, or rest/pause)."""
    pitches: list[int]                      # MIDI pitches (multiple = chord)
    velocity: float = 0.8                   # 0.0-1.0
    duration_beats: float = 1.0             # how many beats this event lasts
    sustain: bool = False                   # hold notes through next event/rest
    chord_name: str = ""                    # display name, e.g. "Am7"
    note_type: NoteType = NoteType.CHORD
    position: NotePosition = field(default_factory=NotePosition)

    @staticmethod
    def rest(duration_beats: float = 1.0) -> "NoteEvent":
        """Create a pause. Previous sustained notes keep sounding."""
        return NoteEvent(
            pitches=[], velocity=0, duration_beats=duration_beats,
            note_type=NoteType.REST, chord_name="_",
        )


# ─── Track metadata ──────────────────────────────────────────────────────────

@dataclass
class TrackMeta:
    """Metadata describing a track's role and state."""
    name: str
    instrument_name: str            # SCAMP instrument / preset name
    preset: Optional[int] = None    # soundfont preset number (None = auto)
    solo: bool = False
    muted: bool = False


# ─── Tick message sent from Timer → Track ─────────────────────────────────────

class TickType(Enum):
    BEAT = auto()       # regular beat tick
    STOP = auto()       # stop the track thread
    RESET = auto()      # reset position to beginning


@dataclass
class TickMessage:
    tick_type: TickType
    beat_number: int = 0            # global beat counter (0-based, monotonic)
    beat_in_bar: int = 0            # beat within current bar (0-based)
    bar_number: int = 0             # current bar (0-based)
    beats_per_bar: int = 4          # from time signature
    beat_duration_s: float = 0.0    # real-time duration of one beat


# ─── Track ────────────────────────────────────────────────────────────────────

class Track:
    """A playback track that runs in its own thread.

    Receives TickMessages from the Timer and plays NoteEvents in sequence.
    """

    def __init__(self, meta: TrackMeta, instrument,
                 events: list[NoteEvent] | None = None):
        self.meta = meta
        self.instrument = instrument  # SCAMP ScampInstrument
        self.events: list[NoteEvent] = events or []
        self.queue: Queue[TickMessage] = Queue()
        self._thread: threading.Thread | None = None
        self._active_notes: list = []       # currently sounding note handles
        self._position: int = 0             # current event index
        self._remaining: float = 0.0        # beats remaining on current event
        self._looping: bool = False
        self._wait_for_bar: bool = False    # wait for bar boundary before playing
        self._started: bool = False         # has this track started playing?

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def looping(self) -> bool:
        return self._looping

    @looping.setter
    def looping(self, value: bool):
        self._looping = value

    @property
    def wait_for_bar(self) -> bool:
        return self._wait_for_bar

    @wait_for_bar.setter
    def wait_for_bar(self, value: bool):
        self._wait_for_bar = value

    def start(self):
        """Start the track thread."""
        if self.is_running:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        """Signal the track thread to stop and wait."""
        self.queue.put(TickMessage(TickType.STOP))
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None

    def reset(self):
        """Reset playback position to the start."""
        self._release_all()
        self._position = 0
        self._remaining = 0.0
        self._started = False

    def set_events(self, events: list[NoteEvent]):
        """Replace current events (takes effect on next beat)."""
        self.events = events
        self.reset()

    def total_beats(self) -> float:
        """Total duration of all events in beats."""
        return sum(e.duration_beats for e in self.events)

    def _release_all(self):
        """Release any currently sounding notes."""
        for h in self._active_notes:
            try:
                h.end()
            except Exception:
                pass
        self._active_notes.clear()

    def _release_non_sustained(self):
        """Release notes only if current event is not sustained."""
        # Check the event that just finished
        if self._position > 0 and self._position <= len(self.events):
            prev = self.events[self._position - 1]
            if prev.sustain:
                return  # keep sounding
        self._release_all()

    def _run(self):
        """Main track loop — waits for tick messages and plays events."""
        while True:
            try:
                msg = self.queue.get(timeout=5)
            except Empty:
                continue

            if msg.tick_type == TickType.STOP:
                self._release_all()
                return

            if msg.tick_type == TickType.RESET:
                self.reset()
                continue

            if msg.tick_type == TickType.BEAT:
                self._on_beat(msg)

    def _on_beat(self, msg: TickMessage):
        """Handle a single beat tick."""
        if not self.events:
            return

        # Bar synchronization: wait until beat 0 of a bar
        if self._wait_for_bar and not self._started:
            if msg.beat_in_bar != 0:
                return
            self._started = True
            self._wait_for_bar = False

        # If we're in the middle of a multi-beat event, count down
        if self._remaining > 0:
            self._remaining -= 1.0
            if self._remaining <= 0:
                self._release_non_sustained()
                self._advance()
                # Immediately try to play next event on same beat
                self._try_play(msg)
            return

        self._try_play(msg)

    def _try_play(self, msg: TickMessage):
        """Try to play the event at current position."""
        if self._position >= len(self.events):
            if self._looping:
                self._position = 0
            else:
                return

        event = self.events[self._position]
        self._play_event(event, msg)

    def _play_event(self, event: NoteEvent, msg: TickMessage):
        """Start playing a note event."""
        if event.note_type == NoteType.REST:
            # Pause: do NOT release sustained notes from previous event
            self._remaining = event.duration_beats - 1.0
            if self._remaining <= 0:
                self._advance()
            return

        # For non-rest events, release previous notes
        self._release_all()

        if not event.pitches:
            self._remaining = event.duration_beats - 1.0
            if self._remaining <= 0:
                self._advance()
            return

        # Play notes unless muted
        if not self.meta.muted:
            for pitch in event.pitches:
                h = self.instrument.start_note(pitch, event.velocity)
                self._active_notes.append(h)

        self._remaining = event.duration_beats - 1.0
        if self._remaining <= 0:
            if event.duration_beats < 1.0:
                hold_time = event.duration_beats * msg.beat_duration_s
                t = threading.Timer(hold_time, self._release_all)
                t.daemon = True
                t.start()
            elif not event.sustain:
                self._release_all()
            self._advance()

    def _advance(self):
        """Move to the next event."""
        self._position += 1
        if self._position >= len(self.events) and self._looping:
            self._position = 0


# ─── Timer ────────────────────────────────────────────────────────────────────

class Timer:
    """Central clock that sends beat ticks to all registered tracks.

    Tracks bar/beat position based on time signature.
    """

    def __init__(self, bpm: float = 90, time_sig: TimeSignature | None = None):
        self._bpm = bpm
        self._time_sig = time_sig or TimeSignature()
        self._tracks: list[Track] = []
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._beat_counter = 0
        self._lock = threading.Lock()

    @property
    def bpm(self) -> float:
        return self._bpm

    @bpm.setter
    def bpm(self, value: float):
        self._bpm = max(10, min(400, value))

    @property
    def time_sig(self) -> TimeSignature:
        return self._time_sig

    @time_sig.setter
    def time_sig(self, value: TimeSignature):
        self._time_sig = value

    @property
    def beat_duration_s(self) -> float:
        return 60.0 / self._bpm

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def beat_counter(self) -> int:
        return self._beat_counter

    @property
    def current_bar(self) -> int:
        return self._beat_counter // self._time_sig.beats_per_bar

    @property
    def current_beat_in_bar(self) -> int:
        return self._beat_counter % self._time_sig.beats_per_bar

    def add_track(self, track: Track):
        with self._lock:
            self._tracks.append(track)

    def remove_track(self, track: Track):
        with self._lock:
            if track in self._tracks:
                self._tracks.remove(track)

    def start(self):
        """Start the timer thread (sends ticks to all tracks)."""
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the timer."""
        self._running = False
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None

    def _run(self):
        """Timer loop — fires beat ticks at BPM rate."""
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            beat_dur = self.beat_duration_s
            bpb = self._time_sig.beats_per_bar
            bar = self._beat_counter // bpb
            beat_in_bar = self._beat_counter % bpb

            msg = TickMessage(
                tick_type=TickType.BEAT,
                beat_number=self._beat_counter,
                beat_in_bar=beat_in_bar,
                bar_number=bar,
                beats_per_bar=bpb,
                beat_duration_s=beat_dur,
            )
            with self._lock:
                for track in list(self._tracks):
                    track.queue.put(msg)
            self._beat_counter += 1

            next_tick += beat_dur
            sleep_time = next_tick - time.monotonic()
            if sleep_time > 0:
                self._stop_event.wait(sleep_time)


# ─── Engine ───────────────────────────────────────────────────────────────────

class Engine:
    """High-level manager: SCAMP session + Timer + Tracks.

    Supports multiple named tracks with a 'current track' concept.
    """

    def __init__(self, bpm: float = 90, time_sig: TimeSignature | None = None):
        self._time_sig = time_sig or TimeSignature()
        self.session = Session()
        self.session.tempo = bpm
        self.timer = Timer(bpm, self._time_sig)
        self.tracks: dict[str, Track] = {}
        self._current_track_name: str | None = None
        self._metronome_track: Track | None = None

    @property
    def bpm(self) -> float:
        return self.timer.bpm

    @bpm.setter
    def bpm(self, value: float):
        self.timer.bpm = value
        self.session.tempo = value

    @property
    def time_sig(self) -> TimeSignature:
        return self._time_sig

    @time_sig.setter
    def time_sig(self, value: TimeSignature):
        self._time_sig = value
        self.timer.time_sig = value
        # Rebuild metronome if running
        if self.metronome_on:
            self.start_metronome(value.beats_per_bar)

    @property
    def current_track_name(self) -> str | None:
        return self._current_track_name

    @property
    def current_track(self) -> Track | None:
        if self._current_track_name:
            return self.tracks.get(self._current_track_name)
        return None

    def switch_track(self, name: str) -> bool:
        """Switch the current track. Returns True if successful."""
        if name in self.tracks:
            self._current_track_name = name
            return True
        return False

    def create_track(
        self,
        name: str,
        instrument_name: str = "piano",
        preset: int | None = None,
        looping: bool = False,
        bar_sync: bool = False,
    ) -> Track:
        """Create a new track with a SCAMP instrument.

        If bar_sync=True, the track will wait for the next bar boundary
        before starting playback.
        """
        if preset is not None:
            instrument = self.session.new_part(instrument_name, preset=preset)
        else:
            instrument = self.session.new_part(instrument_name)
        meta = TrackMeta(name=name, instrument_name=instrument_name, preset=preset)
        track = Track(meta, instrument)
        track.looping = looping
        track.wait_for_bar = bar_sync
        self.tracks[name] = track
        self.timer.add_track(track)
        track.start()
        # Auto-select as current if first non-metronome track
        if self._current_track_name is None and name != "metronome":
            self._current_track_name = name
        return track

    def remove_track(self, name: str):
        """Remove and stop a track."""
        track = self.tracks.pop(name, None)
        if track:
            self.timer.remove_track(track)
            track.stop()
        if self._current_track_name == name:
            # Switch to another track if available
            remaining = [n for n in self.tracks if n != "metronome"]
            self._current_track_name = remaining[0] if remaining else None

    def get_track(self, name: str) -> Track | None:
        return self.tracks.get(name)

    def list_track_names(self) -> list[str]:
        return list(self.tracks.keys())

    def start_metronome(self, beats_per_bar: int | None = None) -> Track:
        """Create or restart the metronome track."""
        if beats_per_bar is None:
            beats_per_bar = self._time_sig.beats_per_bar

        if self._metronome_track and "metronome" in self.tracks:
            self.remove_track("metronome")

        metro = self.create_track(
            "metronome", "Wood Block", preset=115, looping=True,
        )
        events = []
        for i in range(beats_per_bar):
            if i == 0:
                events.append(NoteEvent(
                    pitches=[80], velocity=1.0, duration_beats=0.3,
                    chord_name="tick", note_type=NoteType.SINGLE,
                    position=NotePosition(bar=0, beat=float(i)),
                ))
            else:
                events.append(NoteEvent(
                    pitches=[72], velocity=0.5, duration_beats=0.3,
                    chord_name="tock", note_type=NoteType.SINGLE,
                    position=NotePosition(bar=0, beat=float(i)),
                ))
        metro.set_events(events)
        self._metronome_track = metro
        if not self.timer.is_running:
            self.timer.start()
        return metro

    def stop_metronome(self):
        """Stop and remove the metronome track."""
        if self._metronome_track:
            self.remove_track("metronome")
            self._metronome_track = None
            if not any(t.events for t in self.tracks.values()):
                self.timer.stop()

    @property
    def metronome_on(self) -> bool:
        return self._metronome_track is not None and "metronome" in self.tracks

    def play_once(self, track_name: str, events: list[NoteEvent]):
        """Load events into a track for one-shot playback."""
        track = self.get_track(track_name)
        if not track:
            return
        track.looping = False
        track.set_events(events)
        if not self.timer.is_running:
            self.timer.start()

    def start(self):
        """Start the timer."""
        self.timer.start()

    def stop(self):
        """Stop everything."""
        self.timer.stop()
        for track in list(self.tracks.values()):
            track.stop()
        self.tracks.clear()
        self._current_track_name = None
