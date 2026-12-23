DROP CUER FOR PC
================
Reads a playlist straight from your Rekordbox library, finds the first and
second drop in every track, and sets memory cues on each drop and 16 bars
before it (8 for UK garage). You can set up to 3 cues before each drop and
how far apart they are, e.g. 3 every 16 bars = 48, 32 and 16 bars before.
You can switch to hot cues if you prefer. Saves a file Rekordbox imports. Your Rekordbox database is
only read, never changed.


INSTALL (ONCE)
--------------
1. Install Python 3.12 or 3.13 from https://www.python.org/downloads/
   In the installer, tick "Add python.exe to PATH".
2. Put this "Drop Cuer" folder somewhere permanent, e.g. your Music folder.
   The shortcuts point here, so don't move or delete it afterwards.
3. Double-click "Install Drop Cuer.bat". It installs pyrekordbox (which reads
   Rekordbox's library), adds a Drop Cuer icon to your desktop and Start menu,
   and opens the app.
4. In Rekordbox:
   - Preferences > View: turn on "rekordbox xml" so it shows in the tree.
   - Preferences > Advanced > rekordbox xml > Imported Library:
     choose  C:\Users\<you>\Drop Cuer\drop-cuer.xml
     (The app shows the exact path. Save once first so the file exists.)

From then on, just use the Drop Cuer icon.


EACH MONTH
----------
1. In Rekordbox, put the new downloads in a playlist and let them analyse.
   Check the beat grids look right: cues snap to them.
2. Open Drop Cuer from its icon. It picks your newest playlist and starts
   finding drops straight away.
3. Review: "Needs a look" shows only the tracks it's unsure about.
   Click a cue to hear it, nudge with -8 -1 +1 +8, or click the strip.
   Your changes are kept as you go, so you can close it and carry on later.
4. Press "Save for Rekordbox".
5. In Rekordbox: refresh "rekordbox xml" in the tree, open the Drop Cuer
   playlist, click a track, Ctrl+A, right-click > Import To Collection.
   (Select the tracks, not the playlist: importing the playlist only adds
   tracks Rekordbox doesn't already have.)
6. Go back to Drop Cuer. It checks what arrived and lists anything Rekordbox
   didn't take. If it says nothing has arrived, close Rekordbox and press
   "Check import".
7. Close the Drop Cuer window. It shuts itself down.


SAVES AND BACKUPS
-----------------
Every save stays in drop-cuer.xml as its own playlist until Rekordbox has it,
so you can save several batches and import them together. "Saved for Rekordbox"
under the track list shows what's waiting.
Before each save, the cues and grids those tracks have now are backed up to
C:\Users\<you>\Drop Cuer\backups. Restore one from the same list, then import
it like any other save.


BEAT GRIDS
----------
UPDATING FROM BEFORE VERSION 2: older versions mistimed some MP3s by up to
51 ms, so grids they fixed can be that much early. Open Health in Drop Cuer: it
lists the tracks to re-check.

Drop Cuer checks each Rekordbox grid against the drum hits and fixes ones that
are a few ms out, on the wrong downbeat, or drifting from a slightly wrong BPM.
The note under each track says what changed, with Undo. "Adjust" opens a
zoomed view of the drop with nudge buttons and a click track. Fixed grids are
written into the import file. To leave grids alone, choose "Keep Rekordbox's".


WHY THE IMPORT STEP STAYS
-------------------------
Writing cues straight into Rekordbox's database isn't reliable: for
variable-bitrate MP3s Rekordbox stores extra position data that tools can't
reproduce yet. The XML import is Rekordbox's own route, so it handles every
file type properly.


IF SOMETHING GOES WRONG
-----------------------
- New playlist not listed: press Reload. If it still isn't there, close
  Rekordbox once so it finishes writing its library, then Reload.
- "Couldn't open the Rekordbox library": run "Install Drop Cuer.bat" again
  to update pyrekordbox, then double-click "Check Rekordbox connection.bat"
  and look at what it prints.
- The app writes a log to C:\Users\<you>\Drop Cuer\drop-cuer.log.
- Moved the folder? Run "Install Drop Cuer.bat" again to fix the shortcuts.
- Mac: python3 dropcuer.py --install, then python3 dropcuer.py --app
