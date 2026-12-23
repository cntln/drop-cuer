# Drop Cuer

A desktop helper for Rekordbox that cues a month's worth of new tracks in minutes instead of hours.

It reads a playlist straight from your Rekordbox library, finds the first and second drop in every track, and sets memory cues on each drop plus lead-in cues before it (16 bars for drum & bass, 8 for UK garage, or your own spacing). You review the results, press **Save for Rekordbox**, and import. Your Rekordbox database is only ever read, never written.

Built for a DnB / UK garage setup on an XDJ-RR, but it works with any Rekordbox 6 or 7 library on Windows or Mac.

## What it does

- **Cue batch**: finds drops, places memory or hot cues, checks and fixes beat grids (downbeat on the kick, where the drops land), and moves your existing cues with the grid so the two never go out of step. What you change is kept, so you can stop halfway and carry on later. Keyboard review: arrows to step, 1/2 to hear a drop, ←/→ to nudge, Enter to approve.
- **Saves that stack up**: every save waits in the import file, each as its own playlist, until Rekordbox has it. Drop Cuer then compares and lists anything that didn't arrive. The cues and grids those tracks had are backed up before each save, and can be restored.
- **Download quality check**: flags fake 320s and lossless files made from low-bitrate sources, honest low-bitrate files, and tracks much louder or quieter than the rest of the batch.
- **Wishlist**: paste the tracks you want; it shows what you already own, which versions differ, and what has arrived after each download run.
- **Vibe**: ranks your library from liquid to heavy, learns from your Chill/Heavy labels, and can reorder any playlist.
- **Sets**: reports from your play history (imported from USB).
- **Double drops**: finds pairs whose drops line up, keys mix and low ends don't clash, and plays them beat-matched in the app.
- **Accuracy**: tests drop detection against cues you've placed by hand, shows waveform close-ups of disagreements, learns from your cueing (judged only on tracks it hasn't learned from), and fixes the wrong ones.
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
- `app.html`: the whole interface in one file. The first script, `#engine`, is the audio analysis (grid fitting, drop detection, vibe scoring, quality check). It runs in Web Workers so the page stays smooth.

**MP3 timing.** Encoders add a little silence to the start of an MP3. Browsers cut it off; Rekordbox keeps it, and for files tagged `LAME` it also counts the header frame. The same moment is therefore 51 ms later in Rekordbox for `LAME` files and 25 ms later for `Lavc`/`Lavf` ones. Everything in Drop Cuer uses Rekordbox's clock. Versions before 2.0 didn't correct for this, so grids they "fixed" on those files can be that much early. The Health page lists the tracks to re-check.

**Finding drops.** A first pass looks for the sub-bass jumping to full level. The result is lined up with the track's 8-bar phrases, and drop 2 is then picked by a small ranking model: which later phrase sounds most like drop 1, comes after a proper breakdown, and so on. The built-in weights come from 73 hand-cued tracks. On tracks held back from training it finds drop 1 90% of the time and drop 2 86% (the old rules: 85% and 75%).

## Tests

```
pip install pytest numpy playwright     # plus ffmpeg and Google Chrome
python -m pytest tests
```

They build a small made-up library with known drops, run the real server and window against it, and mimic a Rekordbox import. No real music is included. GitHub runs them on every push.

Files the app writes (the XML, saves, backups, review notes, log, scores, wishlist) live in `~/Drop Cuer/` and are not part of this repository.
