"""
engine.py — Track-based playback engine with central timer.

Architecture:
  Timer ──── tick ───→ Track (piano)
       └─── tick ───→ Track (metronome)
       └─── tick ───→ Track (bass) ...

Each Track runs in its own thread, receiving beat-tick messages from the Timer
via a queue. The Timer is a single thread that fires ticks at BPM rate.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from enum import Enum, auto
from queue import Queue, Empty
from typing import Optional

from scamp import Session


# ─── Note / Event metadata ────────────────────────────────────────────────────

class NoteType(Enum):
    SINGLE = auto()
    CHORD = auto()
    REST = auto()


@dataclass
class NoteEvent:
    """A single playback event (note, chord, or rest)."""
    pitches: list[int]              # MIDI pitches (multiple = chord)
    velocity: float = 0.8           # 0.0-1.0
    duration_beats: float = 1.0     # how many beats this event lasts
    sustain: bool = False           # hold with sustain (don't release early)
    chord_name: str = ""            # display name, e.g. "Am7"
    note_type: NoteType = NoteType.CHORD

    @staticmethod
    def rest(duration_beats: float = 1.0) -> "NoteEvent":
        return NoteEvent(
            pitches=[], velocity=0, duration_beats=duration_beats,
            note_type=NoteType.REST, chord_name="rest",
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
    beat_number: int = 0        # global beat counter
    beat_duration_s: float = 0  # real-time duration of one beat in seconds


# ─── Track ────────────────────────────────────────────────────────────────────

class Track:
    """A playback track that runs in its own thread.

    Receives TickMessages from the Timer and plays NoteEvents in sequence.
    """

    def __init__(self, meta: TrackMeta, instrument, events: list[NoteEvent] | None = None):
        self.meta = meta
        self.instrument = instrument  # SCAMP ScampInstrument
        self.events: list[NoteEvent] = events or []
        self.queue: Queue[TickMessage] = Queue()
        self._thread: threading.Thread | None = None
        self._active_notes: list = []  # currently sounding note handles
        self._position: int = 0        # current event index
        self._remaining: float = 0.0   # beats remaining on current event
        self._looping: bool = False    # whether to loop events

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def looping(self) -> bool:
        return self._looping

    @looping.setter
    def looping(self, value: bool):
        self._looping = value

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

    def set_events(self, events: list[NoteEvent]):
        """Replace current events (takes effect on next beat)."""
        self.events = events
        self.reset()

    def _release_all(self):
        """Release any currently sounding notes."""
        for h in self._active_notes:
            try:
                h.end()
            except Exception:
                pass
        self._active_notes.clear()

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

        # If we're in the middle of a sustained event, decrement remaining
        if self._remaining > 0:
            self._remaining -= 1.0
            if self._remaining <= 0:
                if not self.events[max(0, self._position - 1)].sustain:
                    self._release_all()
                self._advance()
            return

        # Time to play the next event
        if self._position >= len(self.events):
            if self._looping:
                self._position = 0
            else:
                return

        event = self.events[self._position]
        self._play_event(event, msg)

    def _play_event(self, event: NoteEvent, msg: TickMessage):
        """Start playing a note event."""
        self._release_all()

        if event.note_type == NoteType.REST or not event.pitches:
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
            # Short note: hold for fraction of beat, then release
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
    """Central clock that sends beat ticks to all registered tracks."""

    def __init__(self, bpm: float = 90):
        self._bpm = bpm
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
    def beat_duration_s(self) -> float:
        return 60.0 / self._bpm

    @property
    def is_running(self) -> bool:
        return self._running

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
            msg = TickMessage(
                tick_type=TickType.BEAT,
                beat_number=self._beat_counter,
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
    """High-level manager: SCAMP session + Timer + Tracks."""

    def __init__(self, bpm: float = 90):
        self.session = Session()
        self.session.tempo = bpm
        self.timer = Timer(bpm)
        self.tracks: dict[str, Track] = {}
        self._metronome_track: Track | None = None

    @property
    def bpm(self) -> float:
        return self.timer.bpm

    @bpm.setter
    def bpm(self, value: float):
        self.timer.bpm = value
        self.session.tempo = value

    def create_track(
        self,
        name: str,
        instrument_name: str = "piano",
        preset: int | None = None,
        looping: bool = False,
    ) -> Track:
        """Create a new track with a SCAMP instrument."""
        if preset is not None:
            instrument = self.session.new_part(instrument_name, preset=preset)
        else:
            instrument = self.session.new_part(instrument_name)
        meta = TrackMeta(name=name, instrument_name=instrument_name, preset=preset)
        track = Track(meta, instrument)
        track.looping = looping
        self.tracks[name] = track
        self.timer.add_track(track)
        track.start()
        return track

    def remove_track(self, name: str):
        """Remove and stop a track."""
        track = self.tracks.pop(name, None)
        if track:
            self.timer.remove_track(track)
            track.stop()

    def get_track(self, name: str) -> Track | None:
        return self.tracks.get(name)

    def start_metronome(self, beats_per_bar: int = 4) -> Track:
        """Create or restart the metronome track."""
        if self._metronome_track and "metronome" in self.tracks:
            self.remove_track("metronome")

        metro = self.create_track("metronome", "Wood Block", preset=115, looping=True)
        events = []
        for i in range(beats_per_bar):
            if i == 0:
                events.append(NoteEvent(
                    pitches=[80], velocity=1.0, duration_beats=0.3,
                    chord_name="tick", note_type=NoteType.SINGLE,
                ))
            else:
                events.append(NoteEvent(
                    pitches=[72], velocity=0.5, duration_beats=0.3,
                    chord_name="tock", note_type=NoteType.SINGLE,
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
