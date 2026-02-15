# SCAMP Chord Player

CLI tool to play chord progressions through your Mac speakers using [SCAMP](https://scamp.marcevanstein.com/) and FluidSynth with a piano soundfont.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
brew install fluid-synth
pip install scamp pyfluidsynth python-rtmidi
```

## Usage

```bash
source .venv/bin/activate
python3 play_chords.py
```

Enter chords separated by spaces or commas:

```
▶ Fm G C F
▶ Am, Dm, G7, C
▶ F#m Bbmaj7 Eb Cm7
```

### Supported chord types

Major, minor, 7th, maj7, m7, dim, dim7, aug, sus2, sus4, 9, m9, add9, 6, m6, power (5)

Any root note with sharps/flats: `C C# Db D D# Eb E F F# Gb G G# Ab A A# Bb B`

### Commands

| Command    | Description                  |
|------------|------------------------------|
| `bpm <n>`  | Set tempo (default: 90)      |
| `oct <n>`  | Set base octave 1–7 (default: 4) |
| `dur <n>`  | Set chord duration in beats (default: 2) |
| `q` / `quit` | Exit                      |

Arrow keys work for cursor movement (left/right) and history navigation (up/down).
