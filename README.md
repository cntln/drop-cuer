# Drop Cuer

A desktop helper for Rekordbox that cues a month's worth of new tracks in minutes instead of hours.

It reads a playlist straight from your Rekordbox library, finds the first and second drop in every track, and sets memory cues on each drop plus lead-in cues before it (16 bars for drum & bass, 8 for UK garage, or your own spacing). You review the results, press **Save for Rekordbox**, and import. Your Rekordbox database is only ever read, never written.

Built for a DnB / UK garage setup on an XDJ-RR, but it works with any Rekordbox 6 or 7 library on Windows or Mac.

## What it does

- **Cue batch**: finds drops, places memory or hot cues, checks and fixes beat grids (downbeat always on the kick), and moves your existing cues with the grid so the two never go out of step. Keyboard review: arrows to step, 1/2 to hear a drop, ←/→ to nudge, Enter to approve.
- **Download quality check**: flags fake 320s and lossless files made from low-bitrate sources, honest low-bitrate files, and tracks much louder or quieter than the rest of the batch.
- **Wishlist**: paste the tracks you want; it shows what you already own, which versions differ, and what has arrived after each download run.
- **Vibe**: ranks your library from liquid to heavy, learns from your Chill/Heavy labels, and can reorder any playlist.
- **Sets**: reports from your play history (imported from USB).
- **Double drops**: finds pairs whose drops line up, keys mix and low ends don't clash, and plays them beat-matched in the app.
- **Accuracy**: tests drop detection against cues you've placed by hand, shows waveform close-ups of disagreements, tunes itself to your cueing, and fixes the wrong ones.
- **Health**: finds tracks whose files no longer exist.

## Install (Windows)

1. Install Python 3.12 or 3.13 from python.org and tick **Add python.exe to PATH**.
2. Put this folder somewhere permanent (the shortcuts point to it).
3. Double-click **Install Drop Cuer.bat**. It installs [pyrekordbox](https://github.com/dylanljones/pyrekordbox), adds desktop and Start menu shortcuts, and opens the app.
4. In Rekordbox, turn on **rekordbox xml** (Preferences › View) and set Preferences › Advanced › rekordbox xml › Imported Library to the `drop-cuer.xml` path the app shows.

Mac: `python3 dropcuer.py --install`, then `python3 dropcuer.py --app`.

Full instructions, monthly routine and troubleshooting are in [README.txt](README.txt).

## How it works

- `dropcuer.py`: a small local server (127.0.0.1 only) that reads Rekordbox's library with pyrekordbox, parses ANLZ beat grids, serves audio to the app and writes the Rekordbox XML import file.
- `app.html`: the whole interface in one file. Audio analysis (drop detection, grid fitting, vibe scoring, quality check) runs in the browser with Web Audio.

Files the app writes (the XML, log, scores, wishlist) live in `~/Drop Cuer/` and are not part of this repository.
