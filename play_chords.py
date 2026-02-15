#!/usr/bin/env python3
"""
CLI Chord Player — enter chord names and hear them played on piano.

Uses the track-based Engine (engine.py) for playback.
Each track runs in its own thread, driven by a central Timer.

Usage:
    python play_chords.py

Commands:
    <chords>         — e.g. Fm G C F  or  Am, Dm, G7, C
    bpm <n>          — set tempo (default 90)
    oct <n>          — set base octave 1-7 (default 4)
    dur <n>          — chord duration in beats (default 2)
    sustain          — toggle sustain on/off
    metro            — toggle metronome
    mute <track>     — mute a track (piano, metronome)
    unmute <track>   — unmute a track
    solo <track>     — solo a track
    unsolo <track>   — unsolo a track
    tracks           — list all tracks and their status
    q / quit / exit  — exit
"""

import re
import readline  # enables arrow-key cursor movement & session history

from engine import Engine, NoteEvent, NoteType

# ─── Note name → semitone offset from C ────────────────────────────────────────

NOTE_MAP = {
    "C": 0, "C#": 1, "Db": 1,
    "D": 2, "D#": 3, "Eb": 3,
    "E": 4, "Fb": 4, "E#": 5,
    "F": 5, "F#": 6, "Gb": 6,
    "G": 7, "G#": 8, "Ab": 8,
    "A": 9, "A#": 10, "Bb": 10,
    "B": 11, "Cb": 11, "B#": 0,
}

# ─── Chord quality → intervals (semitones from root) ──────────────────────────

CHORD_INTERVALS = {
    "":      [0, 4, 7],          # major
    "m":     [0, 3, 7],          # minor
    "7":     [0, 4, 7, 10],      # dominant 7
    "m7":    [0, 3, 7, 10],      # minor 7
    "maj7":  [0, 4, 7, 11],      # major 7
    "dim":   [0, 3, 6],          # diminished
    "dim7":  [0, 3, 6, 9],       # diminished 7
    "aug":   [0, 4, 8],          # augmented
    "sus2":  [0, 2, 7],          # suspended 2
    "sus4":  [0, 5, 7],          # suspended 4
    "9":     [0, 4, 7, 10, 14],  # dominant 9
    "m9":    [0, 3, 7, 10, 14],  # minor 9
    "add9":  [0, 4, 7, 14],      # add 9
    "6":     [0, 4, 7, 9],       # major 6
    "m6":    [0, 3, 7, 9],       # minor 6
    "5":     [0, 7],             # power chord
}

CHORD_RE = re.compile(
    r"^([A-G][#b]?)(m(?:aj)?7|m9|m6|m|dim7|dim|aug|sus[24]|add9|maj7|9|7|6|5)?$"
)


def parse_chord(symbol: str, base_octave: int = 4) -> tuple[str, list[int]] | None:
    """Parse a chord symbol → (chord_name, [midi_pitches]) or None."""
    m = CHORD_RE.match(symbol.strip())
    if not m:
        return None
    root_name = m.group(1)
    quality = m.group(2) or ""
    if root_name not in NOTE_MAP or quality not in CHORD_INTERVALS:
        return None
    root_midi = 12 * (base_octave + 1) + NOTE_MAP[root_name]
    pitches = [root_midi + i for i in CHORD_INTERVALS[quality]]
    return (symbol.strip(), pitches)


def chords_to_events(
    symbols: list[str], base_octave: int, duration: float, sustain: bool = False,
) -> list[NoteEvent]:
    """Convert chord symbol strings into NoteEvent list."""
    events = []
    for sym in symbols:
        result = parse_chord(sym, base_octave)
        if result is None:
            print(f"  ⚠  Unknown chord: '{sym}' — skipping")
            continue
        name, pitches = result
        events.append(NoteEvent(
            pitches=pitches,
            velocity=0.8,
            duration_beats=duration,
            sustain=sustain,
            chord_name=name,
            note_type=NoteType.CHORD,
        ))
    return events


def tokenize_input(raw: str) -> list[str]:
    """Split user input by commas and/or whitespace."""
    parts = re.split(r"[,\s]+", raw.strip())
    return [p for p in parts if p]


def print_tracks(engine: Engine):
    """Print status of all tracks."""
    if not engine.tracks:
        print("  (no tracks)")
        return
    for name, track in engine.tracks.items():
        flags = []
        if track.meta.muted:
            flags.append("MUTED")
        if track.meta.solo:
            flags.append("SOLO")
        status = " [" + ", ".join(flags) + "]" if flags else ""
        n_events = len(track.events)
        loop = "loop" if track.looping else "once"
        print(f"  {name:12s}  inst={track.meta.instrument_name:12s}  "
              f"events={n_events}  {loop}{status}")


def main():
    bpm = 90
    base_octave = 4
    duration = 2.0
    sustain = False

    print("=" * 56)
    print("  🎹  SCAMP Chord Player  (track engine)")
    print("=" * 56)
    print()
    print("Enter chords: Fm G C F  |  Am, Dm, G7, C")
    print()
    print("Commands:")
    print("  bpm <n>        — tempo          (current: {})".format(bpm))
    print("  oct <n>        — octave 1-7     (current: {})".format(base_octave))
    print("  dur <n>        — beat duration  (current: {})".format(duration))
    print("  sustain        — toggle sustain (current: {})".format(
        "ON" if sustain else "OFF"))
    print("  metro          — toggle metronome")
    print("  mute <track>   — mute track")
    print("  unmute <track> — unmute track")
    print("  solo <track>   — solo track")
    print("  unsolo <track> — unsolo track")
    print("  loop: <chords> — loop chords (e.g. loop: Am Dm G C)")
    print("  + <chords>     — append chords to piano track")
    print("  stop           — stop piano loop")
    print("  tracks         — list tracks")
    print("  q / quit       — exit")
    print()

    # ── Initialise engine ──────────────────────────────────────────────────
    engine = Engine(bpm)
    engine.create_track("piano", "piano")

    print("Ready! Type chords:\n")

    while True:
        try:
            raw = input("▶ ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            engine.stop()
            break

        if not raw:
            continue

        low = raw.lower()

        # ── Quit ───────────────────────────────────────────────────────────
        if low in ("q", "quit", "exit"):
            engine.stop()
            print("Bye!")
            break

        # ── BPM ────────────────────────────────────────────────────────────
        if low.startswith("bpm "):
            try:
                bpm = int(raw.split()[1])
                engine.bpm = bpm
                print(f"  Tempo set to {bpm} BPM")
            except (ValueError, IndexError):
                print("  Usage: bpm <number>")
            continue

        # ── Octave ─────────────────────────────────────────────────────────
        if low.startswith("oct "):
            try:
                val = int(raw.split()[1])
                if 1 <= val <= 7:
                    base_octave = val
                    print(f"  Base octave set to {base_octave}")
                else:
                    print("  Octave must be between 1 and 7")
            except (ValueError, IndexError):
                print("  Usage: oct <number>")
            continue

        # ── Duration ───────────────────────────────────────────────────────
        if low.startswith("dur "):
            try:
                duration = float(raw.split()[1])
                print(f"  Duration set to {duration} beats")
            except (ValueError, IndexError):
                print("  Usage: dur <number>")
            continue

        # ── Sustain toggle ─────────────────────────────────────────────────
        if low == "sustain":
            sustain = not sustain
            print(f"  Sustain {'ON' if sustain else 'OFF'}")
            continue

        # ── Metronome ──────────────────────────────────────────────────────
        if low == "metro":
            if engine.metronome_on:
                engine.stop_metronome()
                print("  🔇 Metronome OFF")
            else:
                engine.start_metronome()
                print("  🔊 Metronome ON ({} BPM)".format(int(engine.bpm)))
            continue

        # ── Mute / Unmute ──────────────────────────────────────────────────
        if low.startswith("mute "):
            name = raw.split()[1] if len(raw.split()) > 1 else ""
            track = engine.get_track(name)
            if track:
                track.meta.muted = True
                print(f"  {name} muted")
            else:
                print(f"  Track '{name}' not found")
            continue

        if low.startswith("unmute "):
            name = raw.split()[1] if len(raw.split()) > 1 else ""
            track = engine.get_track(name)
            if track:
                track.meta.muted = False
                print(f"  {name} unmuted")
            else:
                print(f"  Track '{name}' not found")
            continue

        # ── Solo / Unsolo ──────────────────────────────────────────────────
        if low.startswith("solo "):
            name = raw.split()[1] if len(raw.split()) > 1 else ""
            track = engine.get_track(name)
            if track:
                track.meta.solo = True
                print(f"  {name} soloed")
            else:
                print(f"  Track '{name}' not found")
            continue

        if low.startswith("unsolo "):
            name = raw.split()[1] if len(raw.split()) > 1 else ""
            track = engine.get_track(name)
            if track:
                track.meta.solo = False
                print(f"  {name} unsoloed")
            else:
                print(f"  Track '{name}' not found")
            continue

        # ── Loop / Stop ────────────────────────────────────────────────
        if low.startswith("loop:"):
            chord_part = raw[5:].strip()  # everything after "loop:"
            if not chord_part:
                print("  Usage: loop: Am Dm G C")
                continue
            tokens = tokenize_input(chord_part)
            events = chords_to_events(tokens, base_octave, duration, sustain)
            if not events:
                continue
            track = engine.get_track("piano")
            if track:
                track.looping = True
                track.set_events(events)
                if not engine.timer.is_running:
                    engine.timer.start()
                names = " → ".join(e.chord_name for e in events)
                print(f"  🔁 Looping: {names}")
            continue

        if low == "stop":
            track = engine.get_track("piano")
            if track:
                track.looping = False
                track.reset()
                print("  ⏹  Piano stopped")
            continue

        # ── Append chords ─────────────────────────────────────────────
        if raw.startswith("+"):
            chord_part = raw[1:].strip()
            if not chord_part:
                print("  Usage: + Am Dm G C")
                continue
            tokens = tokenize_input(chord_part)
            new_events = chords_to_events(tokens, base_octave, duration, sustain)
            if not new_events:
                continue
            track = engine.get_track("piano")
            if track:
                track.events.extend(new_events)
                names = " → ".join(e.chord_name for e in new_events)
                total = " → ".join(e.chord_name for e in track.events)
                print(f"  + Appended: {names}")
                print(f"  Track now: {total}")
                if not engine.timer.is_running:
                    engine.timer.start()
            continue

        # ── List tracks ────────────────────────────────────────────────────
        if low == "tracks":
            print_tracks(engine)
            continue

        # ── Parse chords and play on piano track ──────────────────────────
        tokens = tokenize_input(raw)
        events = chords_to_events(tokens, base_octave, duration, sustain)

        if not events:
            continue

        chord_names = " → ".join(e.chord_name for e in events)
        print(f"  Playing: {chord_names}")
        engine.play_once("piano", events)
        print()


if __name__ == "__main__":
    main()
