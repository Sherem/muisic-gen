#!/usr/bin/env python3
"""
CLI Chord Player — enter chord names and hear them played on piano.

Uses the track-based Engine (engine.py) for playback.
Each track runs in its own thread, driven by a central Timer.
Supports multi-track with current-track switching, time signatures,
bar-synchronized playback, and pauses/rests.

Usage:
    python play_chords.py

Chord input:
    <chords>           — e.g. Fm G C F  or  Am, Dm, G7, C
    Use  .  or  _  for a pause/rest (sustained notes keep sounding)

Track commands:
    track add <name> [instrument]  — create track (default: piano)
    track del <name>               — delete track
    track <name>                   — switch to track
    tracks                         — list all tracks

Playback commands:
    loop: <chords>     — loop chords on current track
    + <chords>         — append chords to current track
    stop               — stop current track
    stopall            — stop all tracks

Settings:
    bpm <n>            — tempo (default 90)
    ts <n>/<n>         — time signature (default 4/4)
    oct <n>            — octave 1-7 (default 4)
    dur <n>            — chord duration in beats (default 2)
    sustain            — toggle sustain on/off
    metro              — toggle metronome

Track modifiers:
    mute <track>       — mute track
    unmute <track>     — unmute track
    solo <track>       — solo track
    unsolo <track>     — unsolo track

    q / quit / exit    — exit
"""

import re
import readline  # enables arrow-key cursor movement & session history

from engine import Engine, NoteEvent, NoteType, TimeSignature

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

# Rest/pause tokens
REST_TOKENS = {".", "_", "rest", "-"}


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


def tokens_to_events(
    tokens: list[str], base_octave: int, duration: float, sustain: bool = False,
) -> list[NoteEvent]:
    """Convert token strings (chords + rests) into NoteEvent list."""
    events = []
    for tok in tokens:
        # Rest / pause
        if tok.lower() in REST_TOKENS:
            events.append(NoteEvent.rest(duration))
            continue

        # Chord
        result = parse_chord(tok, base_octave)
        if result is None:
            print(f"  ⚠  Unknown chord: '{tok}' — skipping")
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


def parse_time_sig(text: str) -> TimeSignature | None:
    """Parse '4/4' or '3/4' etc. into a TimeSignature."""
    m = re.match(r"^(\d+)/(\d+)$", text.strip())
    if not m:
        return None
    num, den = int(m.group(1)), int(m.group(2))
    if num < 1 or den < 1:
        return None
    return TimeSignature(beats_per_bar=num, beat_value=den)


def print_tracks(engine: Engine):
    """Print status of all tracks."""
    if not engine.tracks:
        print("  (no tracks)")
        return
    cur = engine.current_track_name
    for name, track in engine.tracks.items():
        marker = "→ " if name == cur else "  "
        flags = []
        if track.meta.muted:
            flags.append("MUTED")
        if track.meta.solo:
            flags.append("SOLO")
        if track.looping:
            flags.append("LOOP")
        status = " [" + ", ".join(flags) + "]" if flags else ""
        n_events = len(track.events)
        evts = " → ".join(e.chord_name for e in track.events) if track.events else "(empty)"
        print(f"{marker}{name:12s}  inst={track.meta.instrument_name:12s}  "
              f"events={n_events}{status}")
        if track.events:
            print(f"    {evts}")


def print_prompt(engine: Engine) -> str:
    """Build a prompt string showing current track."""
    cur = engine.current_track_name or "?"
    return f"[{cur}] ▶ "


def main():
    bpm = 90
    base_octave = 4
    duration = 2.0
    sustain = False

    print("=" * 60)
    print("  🎹  SCAMP Chord Player  (multi-track engine)")
    print("=" * 60)
    print()
    print("Enter chords: Fm G C F  |  Am, Dm, G7, C")
    print("Use . or _ for a rest/pause (sustain keeps sounding)")
    print()
    print("Commands:")
    print(f"  bpm <n>              — tempo          (current: {bpm})")
    print(f"  ts <n>/<n>           — time signature  (current: 4/4)")
    print(f"  oct <n>              — octave 1-7     (current: {base_octave})")
    print(f"  dur <n>              — beat duration  (current: {duration})")
    print(f"  sustain              — toggle sustain (current: {'ON' if sustain else 'OFF'})")
    print("  metro                — toggle metronome")
    print()
    print("  track add <n> [inst] — add track       (inst default: piano)")
    print("  track del <name>     — delete track")
    print("  track <name>         — switch to track")
    print("  tracks               — list all tracks")
    print()
    print("  loop: <chords>       — loop on current track")
    print("  + <chords>           — append to current track")
    print("  stop                 — stop current track")
    print("  stopall              — stop all tracks")
    print()
    print("  mute/unmute <track>  — mute/unmute")
    print("  solo/unsolo <track>  — solo/unsolo")
    print("  q / quit             — exit")
    print()

    # ── Initialise engine ──────────────────────────────────────────────────
    engine = Engine(bpm)
    engine.create_track("piano", "piano")

    print("Ready! Type chords:\n")

    while True:
        try:
            prompt = print_prompt(engine)
            raw = input(prompt).strip()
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

        # ── Time Signature ─────────────────────────────────────────────────
        if low.startswith("ts "):
            ts_text = raw.split(maxsplit=1)[1] if len(raw.split()) > 1 else ""
            ts = parse_time_sig(ts_text)
            if ts:
                engine.time_sig = ts
                print(f"  Time signature set to {ts}")
            else:
                print("  Usage: ts 4/4  or  ts 3/4")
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
                print("  🔊 Metronome ON ({} BPM, {})".format(
                    int(engine.bpm), engine.time_sig))
            continue

        # ── Track management ──────────────────────────────────────────────
        if low.startswith("track "):
            parts = raw.split()
            subcmd = parts[1].lower() if len(parts) > 1 else ""

            # track add <name> [instrument]
            if subcmd == "add":
                if len(parts) < 3:
                    print("  Usage: track add <name> [instrument]")
                    continue
                name = parts[2]
                inst = parts[3] if len(parts) > 3 else "piano"
                if name in engine.tracks:
                    print(f"  Track '{name}' already exists")
                else:
                    bar_sync = engine.timer.is_running
                    engine.create_track(name, inst, bar_sync=bar_sync)
                    engine.switch_track(name)
                    sync_msg = " (bar-synced)" if bar_sync else ""
                    print(f"  Created track '{name}' [{inst}]{sync_msg}")
                continue

            # track del <name>
            if subcmd == "del":
                if len(parts) < 3:
                    print("  Usage: track del <name>")
                    continue
                name = parts[2]
                if name == "metronome":
                    print("  Use 'metro' to toggle metronome")
                elif name in engine.tracks:
                    engine.remove_track(name)
                    print(f"  Deleted track '{name}'")
                    if engine.current_track_name:
                        print(f"  Current track: {engine.current_track_name}")
                else:
                    print(f"  Track '{name}' not found")
                continue

            # track <name> — switch
            if subcmd and subcmd not in ("add", "del"):
                name = parts[1]  # preserve case
                if engine.switch_track(name):
                    print(f"  Switched to track '{name}'")
                else:
                    print(f"  Track '{name}' not found. Use 'track add {name}' to create it.")
                continue

        # ── List tracks ────────────────────────────────────────────────────
        if low == "tracks":
            print_tracks(engine)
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

        # ── Loop on current track ──────────────────────────────────────
        if low.startswith("loop:"):
            chord_part = raw[5:].strip()
            if not chord_part:
                print("  Usage: loop: Am Dm G C")
                continue
            tokens = tokenize_input(chord_part)
            events = tokens_to_events(tokens, base_octave, duration, sustain)
            if not events:
                continue
            track = engine.current_track
            if not track:
                print("  No current track. Use 'track add <name>' first.")
                continue
            track.looping = True
            track.set_events(events)
            if not engine.timer.is_running:
                engine.timer.start()
            names = " → ".join(e.chord_name for e in events)
            print(f"  🔁 Looping on [{engine.current_track_name}]: {names}")
            continue

        # ── Stop current track / Stop all ──────────────────────────────
        if low == "stop":
            track = engine.current_track
            if track:
                track.looping = False
                track.reset()
                print(f"  ⏹  [{engine.current_track_name}] stopped")
            else:
                print("  No current track")
            continue

        if low == "stopall":
            for name, track in engine.tracks.items():
                if name != "metronome":
                    track.looping = False
                    track.reset()
            print("  ⏹  All tracks stopped")
            continue

        # ── Append chords to current track ─────────────────────────────
        if raw.startswith("+"):
            chord_part = raw[1:].strip()
            if not chord_part:
                print("  Usage: + Am Dm G C")
                continue
            tokens = tokenize_input(chord_part)
            new_events = tokens_to_events(tokens, base_octave, duration, sustain)
            if not new_events:
                continue
            track = engine.current_track
            if not track:
                print("  No current track.")
                continue
            track.events.extend(new_events)
            names = " → ".join(e.chord_name for e in new_events)
            total = " → ".join(e.chord_name for e in track.events)
            print(f"  + Appended to [{engine.current_track_name}]: {names}")
            print(f"  Track now: {total}")
            if not engine.timer.is_running:
                engine.timer.start()
            continue

        # ── Parse chords/rests and play on current track ──────────────
        tokens = tokenize_input(raw)
        events = tokens_to_events(tokens, base_octave, duration, sustain)

        if not events:
            continue

        cur_name = engine.current_track_name
        if not cur_name:
            print("  No current track. Use 'track add <name>' first.")
            continue

        chord_names = " → ".join(e.chord_name for e in events)
        print(f"  Playing on [{cur_name}]: {chord_names}")
        engine.play_once(cur_name, events)
        print()


if __name__ == "__main__":
    main()
