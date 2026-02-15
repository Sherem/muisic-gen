#!/usr/bin/env python3
"""
CLI Chord Player — enter chord names and hear them played on piano via SCAMP.

Usage:
    python play_chords.py

Then type chords separated by spaces or commas, e.g.:
    Fm G C F
    Am, Dm, G, C

Supported chord formats:
    C, Cm, C7, Cm7, Cmaj7, Cdim, Caug, Csus2, Csus4, C9, Cm9
    (any root note: C C# Db D D# Eb E F F# Gb G G# Ab A A# Bb B)

Commands:
    q / quit / exit  — exit the program
    bpm <number>     — change tempo (default 90)
    oct <number>     — change base octave (default 4)
    dur <number>     — change chord duration in beats (default 2)
"""

from scamp import Session
import sys
import re
import readline  # enables arrow-key cursor movement & session history
import threading
import time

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

# Regex to parse a chord symbol, e.g. "F#m7", "Bb", "Gsus4"
CHORD_RE = re.compile(
    r"^([A-G][#b]?)(m(?:aj)?7|m9|m6|m|dim7|dim|aug|sus[24]|add9|maj7|9|7|6|5)?$"
)


def parse_chord(symbol: str, base_octave: int = 4) -> list[int] | None:
    """Parse a chord symbol and return a list of MIDI note numbers."""
    m = CHORD_RE.match(symbol.strip())
    if not m:
        return None

    root_name = m.group(1)
    quality = m.group(2) or ""

    if root_name not in NOTE_MAP:
        return None
    if quality not in CHORD_INTERVALS:
        return None

    root_midi = 12 * (base_octave + 1) + NOTE_MAP[root_name]
    intervals = CHORD_INTERVALS[quality]
    return [root_midi + i for i in intervals]


def tokenize_input(raw: str) -> list[str]:
    """Split user input by commas and/or whitespace, stripping empties."""
    parts = re.split(r"[,\s]+", raw.strip())
    return [p for p in parts if p]


def main():
    bpm = 90
    base_octave = 4
    duration = 2.0  # beats
    metro_on = False
    metro_stop = threading.Event()
    metro_thread = None

    print("=" * 56)
    print("  🎹  SCAMP Chord Player")
    print("=" * 56)
    print()
    print("Enter chords separated by spaces or commas.")
    print("Examples:  Fm G C F   |   Am, Dm, G7, C")
    print()
    print("Commands:")
    print("  bpm <n>   — set tempo       (current: {})".format(bpm))
    print("  oct <n>   — set octave 1-7  (current: {})".format(base_octave))
    print("  dur <n>   — beat duration   (current: {})".format(duration))
    print("  metro     — toggle metronome on/off")
    print("  q / quit  — exit")
    print()

    # ── Set up SCAMP session with piano soundfont ──────────────────────────
    session = Session()
    session.tempo = bpm
    piano = session.new_part("piano")  # uses default Merlin.sf2 piano sound
    # High woodblock for beat 1 (accent), low woodblock for other beats
    click = session.new_part("Wood Block", preset=115)

    def metronome_loop(stop_event, beats_per_bar=4):
        """Background metronome using start_note/end_note (non-blocking)."""
        beat = 0
        while not stop_event.is_set():
            pitch = 80 if beat == 0 else 72
            vol = 1.0 if beat == 0 else 0.5
            note = click.start_note(pitch, vol)
            # Note duration ~100ms
            if stop_event.wait(0.1):
                note.end()
                return
            note.end()
            # Wait remainder of beat
            beat_dur = 60.0 / session.tempo
            remaining = beat_dur - 0.1
            if remaining > 0 and stop_event.wait(remaining):
                return
            beat = (beat + 1) % beats_per_bar

    def start_metronome():
        nonlocal metro_thread, metro_on
        metro_stop.clear()
        metro_thread = threading.Thread(
            target=metronome_loop, args=(metro_stop,), daemon=True
        )
        metro_thread.start()
        metro_on = True

    def stop_metronome():
        nonlocal metro_thread, metro_on
        metro_stop.set()
        if metro_thread:
            metro_thread.join(timeout=2)
            metro_thread = None
        metro_on = False

    print("Ready! Type chords:\n")

    while True:
        try:
            raw = input("▶ ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break

        if not raw:
            continue

        # ── Handle commands ────────────────────────────────────────────────
        low = raw.lower()
        if low in ("q", "quit", "exit"):
            stop_metronome()
            print("Bye!")
            break

        if low.startswith("bpm "):
            try:
                bpm = int(raw.split()[1])
                session.tempo = bpm
                print(f"  Tempo set to {bpm} BPM")
            except (ValueError, IndexError):
                print("  Usage: bpm <number>")
            continue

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

        if low.startswith("dur "):
            try:
                duration = float(raw.split()[1])
                print(f"  Duration set to {duration} beats")
            except (ValueError, IndexError):
                print("  Usage: dur <number>")
            continue

        if low == "metro":
            if metro_on:
                stop_metronome()
                print("  🔇 Metronome OFF")
            else:
                start_metronome()
                print("  🔊 Metronome ON ({} BPM)".format(int(session.tempo)))
            continue

        # ── Parse and play chords ──────────────────────────────────────────
        tokens = tokenize_input(raw)
        chords = []
        for tok in tokens:
            notes = parse_chord(tok, base_octave)
            if notes is None:
                print(f"  ⚠  Unknown chord: '{tok}' — skipping")
            else:
                chords.append((tok, notes))

        if not chords:
            continue

        # Display what we're about to play
        chord_names = " → ".join(name for name, _ in chords)
        print(f"  Playing: {chord_names}")

        # Play the chord progression
        for name, notes in chords:
            # Start all notes of the chord simultaneously (non-blocking)
            handles = [piano.start_note(n, 0.8) for n in notes]
            # Hold for duration in real time
            beat_dur = 60.0 / session.tempo
            time.sleep(duration * beat_dur)
            # Release all notes
            for h in handles:
                h.end()

        print()


if __name__ == "__main__":
    main()
