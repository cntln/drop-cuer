#!/usr/bin/env python3
"""
Drop Cuer for PC.

Reads a playlist straight from your Rekordbox library, finds the drops in each
track, and writes drop-cuer.xml for Rekordbox to import. Run it and a page
opens in your browser.

    python dropcuer.py --install   one-time: install pyrekordbox, add desktop and Start menu shortcuts
    python dropcuer.py --app       open Drop Cuer in its own window (what the shortcut runs)
    python dropcuer.py             start and open in your normal browser
    python dropcuer.py --check     print what it can read from Rekordbox, then exit
    python dropcuer.py --out PATH  write the XML somewhere else

Needs Python 3 and pyrekordbox:   python -m pip install pyrekordbox

The Rekordbox database is only read, never written. Cues reach Rekordbox through
its own XML import, which handles every file type safely.
"""
import argparse
import datetime as _dt
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import warnings
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import quoteattr

VERSION = "2.0"
HERE = Path(__file__).resolve().parent
APP_HTML = HERE / "app.html"
# Not in Music or Documents: Windows "Controlled folder access" blocks Python from writing there.
DEFAULT_OUT = Path.home() / "Drop Cuer" / "drop-cuer.xml"
MAX_SAVE = 64 * 1024 * 1024
DEFAULT_PORT = 8765
PING_TIMEOUT = 180   # app mode: quit if the window hasn't checked in for this long (minimised windows check in slowly)
BYE_GRACE = 8        # app mode: quit this long after the window closes, unless it comes back (a reload)
STARTUP_GRACE = 90   # app mode: time allowed for the window to open
AUDIO_TYPES = {
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".aif": "audio/aiff", ".aiff": "audio/aiff",
    ".flac": "audio/flac", ".m4a": "audio/mp4", ".mp4": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
}
_BAD_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class LibError(Exception):
    """A problem worth showing to the user as-is."""


# --------------------------------------------------------------------------
# Rekordbox analysis files
# --------------------------------------------------------------------------
def read_beatgrid(path):
    """Beat grid from a Rekordbox ANLZ .DAT file as [(beat_in_bar, bpm*100, time_ms), ...], or None.

    ANLZ files are big-endian: a PMAI header, then tagged sections. The PQTZ
    section holds one 8-byte entry per beat (beat number, tempo x100, time in ms).
    """
    try:
        data = Path(path).read_bytes()
    except (OSError, TypeError):
        return None
    if len(data) < 12 or data[:4] != b"PMAI":
        return None
    p = struct.unpack_from(">I", data, 4)[0]
    while p + 12 <= len(data):
        tag, len_header, len_tag = struct.unpack_from(">4sII", data, p)
        if len_tag < 12:
            break
        if tag == b"PQTZ" and p + 24 <= len(data):
            n = struct.unpack_from(">I", data, p + 20)[0]
            base = p + len_header
            n = min(n, max(0, (len(data) - base) // 8))
            beats = [struct.unpack_from(">HHI", data, base + 8 * i) for i in range(n)]
            return beats or None
        p += len_tag
    return None


PHRASE_XOR = bytes.fromhex("CBE1EEFAE5EEADEEE9D2E9EBE1E9F3E8E9F4E1")


def _phrase_label(mood, kind):
    """Rekordbox's phrase names, folded to one letter: Intro, Up, Down, Chorus (the drop), Verse, Bridge, Outro."""
    if mood == 1:
        return {1: "I", 2: "U", 3: "D", 5: "C", 6: "O"}.get(kind, "V")
    return {1: "I", 8: "B", 9: "C", 10: "O"}.get(kind, "V")


def read_phrases(path):
    """Rekordbox's phrase analysis from an ANLZ .EXT file as [(beat number from 1, letter), ...], or None."""
    try:
        data = Path(path).read_bytes()
    except (OSError, TypeError):
        return None
    if len(data) < 12 or data[:4] != b"PMAI":
        return None
    p = struct.unpack_from(">I", data, 4)[0]
    while p + 12 <= len(data):
        tag, _len_header, len_tag = struct.unpack_from(">4sII", data, p)
        if len_tag < 12:
            break
        if tag == b"PSSI" and p + 32 <= len(data):
            size, n = struct.unpack_from(">HH", data, p + 14)
            body = bytearray(data[p + 18:p + len_tag])
            if size != 24 or not n or len(body) < 14 + 24 * n:
                return None
            if struct.unpack_from(">H", body, 0)[0] not in (1, 2, 3):  # files exported to USB are scrambled
                body = bytearray(b ^ ((PHRASE_XOR[i % 19] + n) % 256) for i, b in enumerate(body))
            mood = struct.unpack_from(">H", body, 0)[0]
            if mood not in (1, 2, 3):
                return None
            out = []
            for i in range(n):
                _idx, beat, kind = struct.unpack_from(">HHH", body, 14 + 24 * i)
                out.append((beat, _phrase_label(mood, kind)))
            return out if all(b[0] < a[0] for b, a in zip(out, out[1:])) else None
        p += len_tag
    return None


def mp3_encoder(path):
    """The encoder name in an MP3's first frame ("LAME3.99r", "Lavc57.24", ...), or "" if there isn't one."""
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            if head[:3] == b"ID3":
                f.seek(10 + ((head[6] & 127) << 21 | (head[7] & 127) << 14 | (head[8] & 127) << 7 | (head[9] & 127)))
            else:
                f.seek(0)
            b = f.read(4096)
    except (OSError, IndexError):
        return ""
    for tag in (b"Info", b"Xing"):
        i = b.find(tag)
        if 0 <= i and i + 8 <= len(b):
            flags = struct.unpack_from(">I", b, i + 4)[0]
            q = i + 8 + (4 if flags & 1 else 0) + (4 if flags & 2 else 0) + (100 if flags & 4 else 0) + (4 if flags & 8 else 0)
            return b[q:q + 9].decode("latin-1").strip("\0 ")
    return ""


# --------------------------------------------------------------------------
# Rekordbox XML for one playlist (the page reads this, then writes the import file)
# --------------------------------------------------------------------------
def location_url(path):
    p = str(path).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p  # C:/Music/x.mp3 -> /C:/Music/x.mp3
    return "file://localhost" + urllib.parse.quote(p, safe="/:")


def kind_to_num(kind, skip4):
    """Rekordbox database cue Kind -> XML POSITION_MARK Num (-1 memory cue, 0 = hot cue A)."""
    if kind <= 0:
        return -1
    if skip4 and kind >= 5:
        return kind - 2
    return kind - 1


def _clean(s):
    return _BAD_XML_CHARS.sub("", str(s if s is not None else ""))


def _attrs(d):
    return " ".join(f"{k}={quoteattr(_clean(v))}" for k, v in d.items())


def build_playlist_xml(name, tracks, skip4=False):
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<DJ_PLAYLISTS Version="1.0.0">',
        '  <PRODUCT Name="rekordbox" Version="7" Company="AlphaTheta"/>',
        f'  <COLLECTION Entries="{len(tracks)}">',
    ]
    for t in tracks:
        a = {
            "TrackID": t["id"], "Name": t.get("title", ""), "Artist": t.get("artist", ""), "Genre": t.get("genre", ""),
            "Size": str(int(t.get("size") or 0)), "TotalTime": str(int(round(t.get("length") or 0))),
            "AverageBpm": f'{float(t.get("bpm") or 0):.2f}', "DateAdded": t.get("added") or "",
            "Location": location_url(t.get("path") or ""),
        }
        if t.get("bitrate"):
            a["BitRate"] = str(int(t["bitrate"]))
        out.append(f"    <TRACK {_attrs(a)}>")
        last = None
        for beat_no, tempo, ms in t.get("beats") or []:
            if tempo > 0 and tempo != last:
                battito = beat_no if 1 <= beat_no <= 4 else 1
                out.append(f'      <TEMPO Inizio="{ms / 1000:.3f}" Bpm="{tempo / 100:.2f}" Metro="4/4" Battito="{battito}"/>')
                last = tempo
        for c in t.get("cues") or []:
            loop = c.get("out_ms") is not None and c["out_ms"] > c["in_ms"]
            m = {"Name": c.get("comment") or "", "Type": "4" if loop else "0", "Start": f'{c["in_ms"] / 1000:.3f}'}
            if loop:
                m["End"] = f'{c["out_ms"] / 1000:.3f}'
            m["Num"] = str(kind_to_num(int(c.get("kind") or 0), skip4))
            out.append(f"      <POSITION_MARK {_attrs(m)}/>")
        out.append("    </TRACK>")
    out += [
        "  </COLLECTION>",
        "  <PLAYLISTS>",
        '    <NODE Type="0" Name="ROOT" Count="1">',
        f'      <NODE {_attrs({"Name": name, "Type": "1", "KeyType": "0", "Entries": str(len(tracks))})}>',
    ]
    out += [f'        <TRACK Key={quoteattr(_clean(t["id"]))}/>' for t in tracks]
    out += ["      </NODE>", "    </NODE>", "  </PLAYLISTS>", "</DJ_PLAYLISTS>", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Library access
# --------------------------------------------------------------------------
def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ts(v):
    if v is None:
        return 0.0
    if hasattr(v, "timestamp"):
        try:
            return float(v.timestamp())
        except (OverflowError, OSError, ValueError):
            return 0.0
    try:
        return _dt.datetime.fromisoformat(str(v).strip().replace(" ", "T")[:19]).timestamp()
    except ValueError:
        return 0.0


def _date(v):
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v)[:10]


def _key_name(c):
    """The track's key as Rekordbox shows it (e.g. Am, F#, 8A)."""
    try:
        k = getattr(c, "Key", None)
        for attr in ("ScaleName", "Name"):
            v = getattr(k, attr, None) if k is not None else None
            if v:
                return str(v)
    except Exception:
        pass
    try:
        return str(getattr(c, "KeyName", "") or "")
    except Exception:
        return ""


def _rel_name(obj, rel):
    try:
        r = getattr(obj, rel, None)
        if r is not None and getattr(r, "Name", None):
            return str(r.Name)
    except Exception:
        pass
    try:
        return str(getattr(obj, rel + "Name", "") or "")
    except Exception:
        return ""


class Library:
    """Turns a list of track dicts into the playlist XML the page reads, and remembers file paths for playback."""

    def __init__(self):
        self.paths = {}
        self.lock = threading.Lock()
        self.info = {}
        self.skip4 = None

    def finish(self, name, tracks, skip4=False):
        missing, nogrid = [], []
        for t in tracks:
            p = t.get("path") or ""
            if p and os.path.isfile(p):
                self.paths[t["id"]] = p
                if not t.get("size"):
                    try:
                        t["size"] = os.path.getsize(p)
                    except OSError:
                        pass
            else:
                missing.append({"id": t["id"], "path": p})
            if not t.get("beats"):
                nogrid.append(t["id"])
        phrases = {}
        for t in tracks:
            beats = t.get("beats") or []
            ph = [[round(beats[b - 1][2] / 1000.0, 3), k] for b, k in (t.get("phrases") or []) if 0 < b <= len(beats)]
            if ph:
                phrases[t["id"]] = ph
        return {"name": name, "xml": build_playlist_xml(name, tracks, skip4), "missing": missing, "nogrid": nogrid, "phrases": phrases}


class RekordboxLibrary(Library):
    """Reads master.db through pyrekordbox. Read-only: nothing is ever committed."""

    def open(self):
        try:
            import pyrekordbox
        except ImportError:
            raise LibError("pyrekordbox isn’t installed. Run:  python -m pip install pyrekordbox")
        DB = getattr(pyrekordbox, "MasterDatabase", None) or getattr(pyrekordbox, "Rekordbox6Database", None)
        if DB is None:
            raise LibError("This pyrekordbox version can’t read the Rekordbox database. Run:  python -m pip install -U pyrekordbox")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                db = DB()
        except Exception as e:
            raise LibError(
                f"Couldn’t open the Rekordbox library ({type(e).__name__}: {e}). "
                "Check Rekordbox 6 or 7 is installed and has been opened at least once, "
                "and update pyrekordbox:  python -m pip install -U pyrekordbox"
            )
        self.info["pyrekordbox"] = getattr(pyrekordbox, "__version__", "?")
        return db

    @staticmethod
    def close(db):
        try:
            db.close()
        except Exception:
            pass

    def playlists(self):
        with self.lock:
            db = self.open()
            try:
                pls = list(db.get_playlist())
                by_id = {str(p.ID): p for p in pls}
                res = []
                for p in pls:
                    attr = _int(getattr(p, "Attribute", 0))
                    if attr == 1:  # folder
                        continue
                    count = None
                    try:
                        count = db.get_playlist_contents(p).count() if attr == 4 else len(p.Songs)
                    except Exception:
                        pass
                    res.append({
                        "id": str(p.ID), "name": str(p.Name or ""), "path": playlist_path(p, by_id),
                        "count": count, "smart": attr == 4, "created": _ts(getattr(p, "created_at", None)),
                    })
                res.sort(key=lambda x: x["created"], reverse=True)
                return res
            finally:
                self.close(db)

    def playlist_ids(self, names):
        """Which tracks are in the playlists with these names (used to see whether a playlist was imported)."""
        out = {}
        with self.lock:
            db = self.open()
            try:
                for p in db.get_playlist():
                    n = str(p.Name or "")
                    if n in names and _int(getattr(p, "Attribute", 0)) == 0:
                        out.setdefault(n, set()).update(str(c.ID) for c in playlist_contents(db, p))
            finally:
                self.close(db)
        return out

    def playlist(self, pid):
        with self.lock:
            db = self.open()
            try:
                p = next((x for x in db.get_playlist() if str(x.ID) == str(pid)), None)
                if p is None:
                    raise LibError("That playlist isn’t in Rekordbox any more. Press Reload.")
                if self.skip4 is None:
                    self.skip4 = detect_skip4(db)
                tracks = [content_to_track(db, c) for c in playlist_contents(db, p)]
                return self.finish(str(p.Name or "batch"), tracks, self.skip4)
            finally:
                self.close(db)


# --------------------------------------------------------------------------
# Library health: missing files and where they might be now
# --------------------------------------------------------------------------
AUDIO_EXTS = set(AUDIO_TYPES) | {".alac", ".aifc", ".wma"}
SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
             "appdata", "node_modules", "library", "applications", "system", "private", "proc", "dev", "sys", "usr", "bin",
             "sbin", "etc", "var", "tmp", "boot", "snap", "recovery", "msocache", "pioneer", "rekordbox"}
SCAN_BUDGET_S = 180
SCAN_FILE_CAP = 2_000_000
_STREAM_RE = re.compile(r"^[a-z][a-z0-9+.-]{2,}:", re.I)  # tidal:, soundcloud:, beatport: ... (not C:)


def _norm(p):
    return os.path.normcase(os.path.normpath(p)) if p else ""


def _drive(p):
    d = os.path.splitdrive(p)[0]
    if d:
        return d + os.sep
    parts = Path(p).parts
    if len(parts) > 2 and parts[1] in ("Volumes", "media", "mnt"):
        return str(Path(*parts[:3]))
    return os.sep


def _location(p):
    """A readable group for a path: the drive plus its first folder, e.g. E:\\Music."""
    parts = Path(p).parts
    d = _drive(p)
    n = len(Path(d).parts)
    return str(Path(*parts[: n + 1])) if len(parts) > n + 1 else d


def library_snapshot(db):
    contents = list(db.get_content())
    pl_names = {}
    try:
        pls = list(db.get_playlist())
        by_id = {str(p.ID): p for p in pls}
        for p in pls:
            if _int(getattr(p, "Attribute", 0)) != 0:
                continue
            name = playlist_path(p, by_id)
            for sp in getattr(p, "Songs", []) or []:
                cid = getattr(sp, "ContentID", None)
                if cid is None and getattr(sp, "Content", None) is not None:
                    cid = sp.Content.ID
                if cid is not None:
                    pl_names.setdefault(str(cid), []).append(name)
    except Exception:
        logging.exception("Reading playlists for library health failed")
    cue_count = {}
    try:
        for q in db.get_cue():
            k = str(getattr(q, "ContentID", ""))
            cue_count[k] = cue_count.get(k, 0) + 1
    except Exception:
        logging.exception("Reading cues for library health failed")
    out = []
    for c in contents:
        cid = str(c.ID)
        out.append({
            "id": cid, "title": str(getattr(c, "Title", "") or ""), "artist": _rel_name(c, "Artist"),
            "path": str(getattr(c, "FolderPath", "") or ""), "size": _int(getattr(c, "FileSize", 0)),
            "added": _date(getattr(c, "DateCreated", None) or getattr(c, "created_at", None)),
            "playlists": sorted(set(pl_names.get(cid, []))), "cues": cue_count.get(cid, 0),
        })
    return out


def default_search_roots(existing_paths, missing_paths):
    roots = set()
    home = Path.home()
    for sub in ("Music", "Downloads", "Desktop", "Documents"):
        if (home / sub).is_dir():
            roots.add(str(home / sub))
    # where your library lives now: the first two folders of every track that's still there
    for p in existing_paths:
        parts = Path(p).parts
        n = len(Path(_drive(p)).parts)
        if len(parts) > n + 1:
            roots.add(str(Path(*parts[: n + 2])) if len(parts) > n + 2 else str(Path(*parts[: n + 1])))
    # the nearest folder that still exists above each missing file
    for p in missing_paths:
        d = Path(p).parent
        while d != d.parent and not d.is_dir():
            d = d.parent
        if d != d.parent and str(d) != str(home) and len(d.parts) > 1:
            roots.add(str(d))
    # every connected drive other than the system drive
    if os.name == "nt":
        sysd = (os.environ.get("SystemDrive", "C:") + "\\").upper()
        for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
            d = letter + ":\\"
            if d.upper() != sysd and os.path.isdir(d):
                roots.add(d)
    else:
        for base in ("/Volumes", "/media", "/mnt"):
            try:
                for e in os.scandir(base):
                    if e.is_dir() and e.name != "Macintosh HD":
                        roots.add(e.path)
            except OSError:
                pass
    # drop roots that sit inside another root
    keep = []
    for r in sorted(roots, key=lambda x: len(_norm(x))):
        nr = _norm(r)
        if not any(nr == _norm(k) or nr.startswith(_norm(k).rstrip(os.sep) + os.sep) for k in keep):
            keep.append(r)
    return keep


class HealthScan:
    """Background job: check every track's file, then look for missing ones by filename."""

    def __init__(self, lib):
        self.lib = lib
        self.lock = threading.Lock()
        self.state = {"status": "idle"}

    def status(self):
        with self.lock:
            return dict(self.state)

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def start(self, extra_roots=()):
        with self.lock:
            if self.state.get("status") == "running":
                return False
            self.state = {"status": "running", "phase": "Reading your Rekordbox library…", "started": time.time()}
        threading.Thread(target=self._run, args=(list(extra_roots),), daemon=True).start()
        return True

    def _run(self, extra_roots):
        try:
            self._set(result=self.scan(extra_roots), status="done", phase="", finished=time.time())
        except LibError as e:
            self._set(status="error", error=str(e))
        except Exception as e:
            logging.exception("Library health scan failed")
            self._set(status="error", error=f"{type(e).__name__}: {e}")

    def scan(self, extra_roots):
        with self.lib.lock:
            db = self.lib.open()
            try:
                tracks = library_snapshot(db)
            finally:
                self.lib.close(db)
        self._set(phase=f"Checking {len(tracks):,} files…")
        missing, existing, streaming = [], [], 0
        for t in tracks:
            p = t["path"]
            if not p:
                continue
            if _STREAM_RE.match(p) and not os.path.splitdrive(p)[0]:
                streaming += 1
                continue
            (existing if os.path.isfile(p) else missing).append(t)
        roots = default_search_roots([t["path"] for t in existing], [t["path"] for t in missing])
        for r in extra_roots:
            if r and os.path.isdir(r) and _norm(r) not in {_norm(x) for x in roots}:
                roots.append(r)
        found_index, scanned, truncated = {}, 0, False
        if missing:
            wanted = {Path(t["path"]).name.lower() for t in missing}
            t0 = time.time()
            stack = list(roots)
            seen = set()
            while stack:
                d = stack.pop()
                nd = _norm(d)
                if nd in seen:
                    continue
                seen.add(nd)
                try:
                    it = os.scandir(d)
                except OSError:
                    continue
                with it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                n = e.name.lower()
                                if not n.startswith((".", "$")) and n not in SKIP_DIRS:
                                    stack.append(e.path)
                            elif e.name.lower() in wanted:
                                found_index.setdefault(e.name.lower(), []).append(e.path)
                            scanned += 1
                        except OSError:
                            continue
                if scanned % 2000 < 50:
                    self._set(phase=f"Looking for {len(missing):,} missing files · {scanned:,} files checked…")
                if time.time() - t0 > SCAN_BUDGET_S or scanned > SCAN_FILE_CAP:
                    truncated = True
                    break
        # match each missing track to a file with the same name; same size means it's almost certainly the same file
        out_missing = []
        for t in missing:
            p = t["path"]
            cands = found_index.get(Path(p).name.lower(), [])
            match, exact = None, False
            for c in cands:
                try:
                    if t["size"] and os.path.getsize(c) == t["size"]:
                        match, exact = c, True
                        break
                except OSError:
                    pass
            if not match and cands:
                match = cands[0]
            drv = _drive(p)
            if not os.path.isdir(drv):
                reason = "drive"
            elif not os.path.isdir(os.path.dirname(p)):
                reason = "folder"
            else:
                reason = "file"
            out_missing.append(dict(t, location=_location(p), reason=reason, drive=drv,
                                    match=match, exact=exact, matches=len(cands)))
        return {
            "total": len(tracks), "ok": len(existing), "streaming": streaming, "missing": out_missing,
            "roots": roots, "scanned": scanned, "truncated": truncated,
        }


# --------------------------------------------------------------------------
# Whole library: tracks, play history, saved vibe scores
# --------------------------------------------------------------------------
def _hist_date(h):
    d = getattr(h, "DateCreated", None) or getattr(h, "created_at", None)
    return _date(d)


def read_history(db):
    """Rekordbox's play history: one entry per set, oldest first, with the tracks in play order."""
    sessions = []
    try:
        hs = list(db.get_history())
    except Exception:
        logging.exception("Reading play history failed")
        return sessions
    songs = {}
    try:
        for sh in db.get_history_songs():
            songs.setdefault(str(getattr(sh, "HistoryID", "")), []).append((_int(getattr(sh, "TrackNo", 0)), str(getattr(sh, "ContentID", ""))))
    except Exception:
        logging.exception("Reading play history tracks failed")
    for hst in hs:
        if _int(getattr(hst, "Attribute", 0)) == 1:  # year / month folders
            continue
        tracks = [cid for _, cid in sorted(songs.get(str(hst.ID), []))]
        if not tracks:
            continue
        sessions.append({"id": str(hst.ID), "name": str(getattr(hst, "Name", "") or ""), "date": _hist_date(hst), "tracks": tracks})
    sessions.sort(key=lambda x: (x["date"], x["name"]))
    return sessions


class VibeCache:
    """Vibe measurements per track, kept next to the XML so the library is only scored once."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.items = None
        self.labels = {}

    def load(self):
        with self.lock:
            if self.items is None:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    self.items, self.labels = data.get("items", {}), data.get("labels", {})
                except (OSError, ValueError):
                    self.items, self.labels = {}, {}
            return self.items

    def set_label(self, cid, label):
        self.load()
        with self.lock:
            if label in ("chill", "heavy"):
                self.labels[str(cid)] = label
            else:
                self.labels.pop(str(cid), None)
        return self.merge({})

    def merge(self, items):
        self.load()
        with self.lock:
            for k, v in items.items():
                if isinstance(v, dict):
                    self.items[str(k)] = v
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps({"version": 1, "items": self.items, "labels": self.labels}, separators=(",", ":")), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:
                logging.exception("Saving vibe cache failed")
            return len(self.items)

    def clear(self):
        with self.lock:
            self.items = {}
            self.labels = {}
            try:
                self.path.unlink()
            except OSError:
                pass


def library_overview(lib, cache):
    # Artist and genre are looked up through the database, so read everything before it's closed.
    with lib.lock:
        db = lib.open()
        try:
            contents = []
            for c in db.get_content():
                bpm = _num(getattr(c, "BPM", 0)) or 0.0
                contents.append({
                    "id": str(c.ID), "path": str(getattr(c, "FolderPath", "") or ""), "title": str(getattr(c, "Title", "") or ""),
                    "artist": _rel_name(c, "Artist"), "genre": _rel_name(c, "Genre"), "bpm": bpm / 100.0 if bpm > 1000 else bpm,
                    "key": _key_name(c), "size": _int(getattr(c, "FileSize", 0)), "dbPlays": _int(getattr(c, "DJPlayCount", 0)),
                    "added": _date(getattr(c, "DateCreated", None) or getattr(c, "created_at", None)),
                })
            history = read_history(db)
        finally:
            lib.close(db)
    plays, last = {}, {}
    for h in history:
        for cid in h["tracks"]:
            plays[cid] = plays.get(cid, 0) + 1
            if h["date"] > last.get(cid, ""):
                last[cid] = h["date"]
    cached = cache.load()
    tracks = []
    for c in contents:
        cid, path, size = c["id"], c["path"], c["size"]
        if not path or (_STREAM_RE.match(path) and not os.path.splitdrive(path)[0]):
            continue
        exists = os.path.isfile(path)
        if exists:
            lib.paths[cid] = path
        v = cached.get(cid)
        tracks.append({
            "id": cid, "title": c["title"] or Path(path).stem, "artist": c["artist"], "genre": c["genre"],
            "bpm": round(c["bpm"], 2), "key": c["key"], "size": size, "exists": exists, "added": c["added"],
            "plays": plays.get(cid, 0), "dbPlays": c["dbPlays"], "last": last.get(cid, ""),
            "vf": v if (v and (not size or v.get("size") == size)) else None,
        })
    return {"tracks": tracks, "history": history, "labels": dict(cache.labels)}


def cue_candidates(lib):
    """Tracks you've cued yourself: every cue position per track, for checking drop detection against."""
    with lib.lock:
        db = lib.open()
        try:
            cues, mem = {}, {}
            for q in db.get_cue():
                ms = _num(getattr(q, "InMsec", None))
                if ms is None or ms < 0:
                    continue
                cid = str(getattr(q, "ContentID", ""))
                cues.setdefault(cid, []).append(round(ms / 1000.0, 3))
                if _int(getattr(q, "Kind", 0)) == 0:  # memory cue (hot cues are Kind 1-8)
                    mem.setdefault(cid, []).append(round(ms / 1000.0, 3))
            out = []
            for c in db.get_content():
                cid = str(c.ID)
                times = sorted(set(cues.get(cid, [])))
                if len(times) < 2:
                    continue
                path = str(getattr(c, "FolderPath", "") or "")
                if not path or not os.path.isfile(path):
                    continue
                bpm = _num(getattr(c, "BPM", 0)) or 0.0
                out.append({"id": cid, "title": str(getattr(c, "Title", "") or Path(path).stem), "artist": _rel_name(c, "Artist"),
                            "genre": _rel_name(c, "Genre"), "bpm": bpm / 100.0 if bpm > 1000 else bpm, "cues": times,
                            "mem": sorted(set(mem.get(cid, [])))})
                lib.paths[cid] = path
        finally:
            lib.close(db)
    return {"tracks": out}


def track_xml(lib, cid):
    with lib.lock:
        db = lib.open()
        try:
            c = None
            try:
                res = db.get_content(ID=cid)  # pyrekordbox returns the track itself when asked by ID
                c = res if hasattr(res, "ID") else next(iter(res or []), None)
            except Exception:
                c = next((x for x in db.get_content() if str(x.ID) == str(cid)), None)
            if c is None:
                raise LibError("That track isn’t in Rekordbox any more.")
            if lib.skip4 is None:
                lib.skip4 = detect_skip4(db)
            t = content_to_track(db, c)
        finally:
            lib.close(db)
    return lib.finish("track", [t], lib.skip4)


def read_tracks(lib, ids):
    """Tracks by ID, in the order asked for, with their cues and beat grid as Rekordbox has them now."""
    want = [str(i) for i in ids]
    with lib.lock:
        db = lib.open()
        try:
            if lib.skip4 is None:
                lib.skip4 = detect_skip4(db)
            by_id = {}
            for i in dict.fromkeys(want):
                c = None
                try:
                    res = db.get_content(ID=i)
                    c = res if hasattr(res, "ID") else next(iter(res or []), None)
                except Exception:
                    c = None
                if c is not None:
                    by_id[i] = c
            if len(by_id) < len(set(want)):
                rest = set(want) - set(by_id)
                for c in db.get_content():
                    if str(c.ID) in rest:
                        by_id[str(c.ID)] = c
            done = {i: content_to_track(db, c) for i, c in by_id.items()}
            return [done[i] for i in want if i in done]
        finally:
            lib.close(db)


def tracks_xml(lib, ids, name):
    """Several tracks as one Cue batch playlist (used to fix cues from the Accuracy and Health pages)."""
    tracks = read_tracks(lib, ids)
    if not tracks:
        raise LibError("None of those tracks are in Rekordbox any more.")
    return lib.finish(name, tracks, lib.skip4)


# --------------------------------------------------------------------------
# Saves waiting to be imported, backups, and checking what Rekordbox took
# --------------------------------------------------------------------------
KEEP_BACKUPS = 40
KEEP_DONE = 12
CUE_TOL = 0.015   # seconds: Rekordbox rounds cue times slightly
GRID_TOL = 0.006
OWN_CUE = re.compile(r"^Drop [12]( -\d+)?$")


def _marks(track_el):
    out = []
    for m in track_el.findall("POSITION_MARK"):
        try:
            out.append((float(m.get("Start")), int(m.get("Num") or -1)))
        except (TypeError, ValueError):
            continue
    return out


def _grid(track_el):
    """(time of the first downbeat, BPM) from a track's first TEMPO."""
    t = track_el.find("TEMPO")
    try:
        bpm = float(t.get("Bpm"))
        return (float(t.get("Inizio")) + ((1 - int(t.get("Battito") or 1)) % 4) * 60.0 / bpm, bpm)
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        return None


def same_grid(a, b):
    """Do two constant grids (first downbeat, BPM) put their bar lines in the same place?"""
    if not a or not b or abs(a[1] - b[1]) >= 0.015:
        return a == b
    bar = 240.0 / a[1]
    d = (a[0] - b[0]) % bar
    return min(d, bar - d) <= GRID_TOL


def _has(marks, m):
    return any(n == m[1] and abs(t - m[0]) <= CUE_TOL for t, n in marks)


def compare_track(before, want, now):
    """What happened to one saved track. before/want/now = (marks, grid). Returns ("yes" | "part" | "no", [reasons])."""
    new = [m for m in want[0] if not _has(before[0], m)]
    old = [m for m in before[0] if not _has(want[0], m)]
    grid = want[1] is not None and not same_grid(before[1], want[1])
    got = sum(_has(now[0], m) for m in new)
    left = sum(_has(now[0], m) for m in old)
    grid_ok = grid and same_grid(now[1], want[1])
    lost = sum(not _has(now[0], m) for m in want[0])
    if not new and not old and not grid:
        return ("part", [["cues", lost]]) if lost else ("yes", [])
    changed = got > 0 or left < len(old) or grid_ok
    if not changed:
        return "no", []
    why = []
    if lost:
        why.append(["cues", lost])
    if left:
        why.append(["old", left])
    if grid and not grid_ok:
        why.append(["grid", 1])
    return ("part" if why else "yes"), why


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    os.replace(tmp, path)


class SaveStore:
    """Every save is kept until Rekordbox has it. drop-cuer.xml holds all of them, one playlist each, so a new save
    never replaces one you haven't imported yet. Your cues are backed up before each cue save."""

    def __init__(self, out_path):
        self.out = Path(out_path)
        self.dir = self.out.parent / "saves"
        self.backups = self.out.parent / "backups"
        self.lock = threading.RLock()
        self.items = None

    # -- index
    def load(self):
        with self.lock:
            if self.items is None:
                try:
                    self.items = json.loads((self.dir / "index.json").read_text(encoding="utf-8"))["saves"]
                except (OSError, ValueError, KeyError, TypeError):
                    self.items = []
                    self._adopt()
            return self.items

    def _adopt(self):
        """First run after updating: keep whatever is in the old single-save file."""
        try:
            root = ET.fromstring(self.out.read_bytes())
            node = next(n for n in root.iter("NODE") if n.get("Type") == "1")
            ids = [t.get("TrackID") for t in root.find("COLLECTION")]
            if ids:
                kind = "cues" if any(t.find("POSITION_MARK") is not None for t in root.find("COLLECTION")) else "playlist"
                sid = "old"
                _write(self.dir / (sid + ".xml"), self.out.read_bytes())
                self.items.append({"id": sid, "name": node.get("Name") or "Drop Cuer", "kind": kind, "when": self.out.stat().st_mtime,
                                   "ids": ids, "n": len(ids), "state": "waiting", "before": None})
                self._index()
        except Exception:
            pass

    def _index(self):
        _write(self.dir / "index.json", json.dumps({"saves": self.items}, separators=(",", ":")))

    def waiting(self):
        return [x for x in self.load() if x["state"] != "done"]

    def public(self):
        with self.lock:
            return [{k: x.get(k) for k in ("id", "name", "kind", "when", "n", "state", "result", "checked")} for x in reversed(self.load())]

    # -- adding
    def add_xml(self, lib, data, kind):
        root = ET.fromstring(data)
        coll = root.find("COLLECTION")
        node = next((n for n in root.iter("NODE") if n.get("Type") == "1"), None)
        if coll is None or node is None or not len(coll):
            raise LibError("There are no tracks in that save.")
        ids, before, note = [t.get("TrackID") for t in coll], None, None
        if kind in ("cues", "grids"):
            try:
                tracks = read_tracks(lib, ids)
                xml = build_playlist_xml(node.get("Name") or "Backup", tracks, lib.skip4)
                note = self._backup(node.get("Name") or "Backup", xml)
                before = {t.get("TrackID"): [_marks(t), _grid(t)] for t in ET.fromstring(xml.encode("utf-8")).find("COLLECTION")}
            except Exception:
                logging.exception("Backing up cues before saving failed")
        return self._add(lib, node.get("Name") or "Drop Cuer", kind, ids, data, before), note

    def add_playlist(self, lib, name, ids):
        ids = [t["id"] for t in read_tracks(lib, ids)]
        if not ids:
            raise LibError("None of those tracks are in Rekordbox any more.")
        return self._add(lib, name, "playlist", ids, None, None)

    def _add(self, lib, name, kind, ids, data, before):
        with self.lock:
            self.load()
            sid = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + "%03d" % (int(time.time() * 1000) % 1000)
            if data is not None:
                _write(self.dir / (sid + ".xml"), data)
            for x in [x for x in self.items if x["state"] != "done" and x["name"] == name]:  # saving the same playlist again
                self._drop(x)
            item = {"id": sid, "name": name, "kind": kind, "when": time.time(), "ids": ids, "n": len(ids), "state": "waiting", "before": before}
            self.items.append(item)
            self._index()
            self.compose(lib)
            return item

    def _drop(self, x):
        self.items.remove(x)
        try:
            (self.dir / (x["id"] + ".xml")).unlink()
        except OSError:
            pass

    def remove(self, lib, sid):
        with self.lock:
            for x in [x for x in self.load() if x["id"] == sid]:
                self._drop(x)
            self._index()
            self.compose(lib)

    def _tracks_of(self, x):
        try:
            return {t.get("TrackID"): t for t in ET.fromstring((self.dir / (x["id"] + ".xml")).read_bytes()).find("COLLECTION")}
        except (OSError, ET.ParseError, TypeError):
            return {}

    def wanted(self):
        """Track ID -> (save id, element) from cue and grid saves; the newest save of a track wins."""
        out = {}
        for x in self.waiting():
            if x["kind"] in ("cues", "grids"):
                for i, el in self._tracks_of(x).items():
                    out[i] = (x["id"], el)
        return out

    def compose(self, lib):
        """Write drop-cuer.xml from every save that's still waiting."""
        with self.lock:
            saves = self.waiting()
            tracks = {i: el for i, (_, el) in self.wanted().items()}
            rest = list(dict.fromkeys(i for x in saves for i in x["ids"] if i not in tracks))
            if rest:  # playlist-only tracks go in exactly as Rekordbox has them now, cues and grid included
                try:
                    now = ET.fromstring(build_playlist_xml("x", read_tracks(lib, rest), lib.skip4).encode("utf-8"))
                    tracks.update({t.get("TrackID"): t for t in now.find("COLLECTION")})
                except LibError:
                    for x in saves:
                        for i, el in self._tracks_of(x).items():
                            tracks.setdefault(i, el)
            root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
            ET.SubElement(root, "PRODUCT", Name="rekordbox", Version="7", Company="AlphaTheta")
            coll = ET.SubElement(root, "COLLECTION", Entries=str(len(tracks)))
            coll.extend(tracks.values())
            top = ET.SubElement(ET.SubElement(root, "PLAYLISTS"), "NODE", Type="0", Name="ROOT", Count=str(len(saves)))
            for x in reversed(saves):
                ids = [i for i in x["ids"] if i in tracks]
                n = ET.SubElement(top, "NODE", Name=x["name"], Type="1", KeyType="0", Entries=str(len(ids)))
                for i in ids:
                    ET.SubElement(n, "TRACK", Key=i)
            ET.indent(root)
            _write(self.out, b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n")

    # -- backups
    def _backup(self, name, xml):
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        safe = re.sub(r"[^\w .()-]+", "_", re.sub(r"^Drop Cuer · ", "", name)).strip(" ._")[:60] or "cues"
        f = self.backups / f"{stamp} {safe}.xml"
        _write(f, xml)
        for old in sorted(self.backups.glob("*.xml"))[:-KEEP_BACKUPS]:
            try:
                old.unlink()
            except OSError:
                pass
        return f.name

    def list_backups(self):
        out = []
        for f in sorted(self.backups.glob("*.xml"), reverse=True) if self.backups.is_dir() else []:
            try:
                head = f.open("rb").read(600)
                m = re.search(rb'Entries="(\d+)"', head)
                out.append({"file": f.name, "when": f.stat().st_mtime, "name": f.stem[20:], "n": int(m.group(1)) if m else 0})
            except OSError:
                continue
        return out

    def restore(self, lib, name):
        f = self.backups / Path(str(name)).name
        if f.suffix != ".xml" or not f.is_file():
            raise LibError("That backup isn’t there any more.")
        root = ET.fromstring(f.read_bytes())
        node = next(n for n in root.iter("NODE") if n.get("Type") == "1")
        node.set("Name", ("Drop Cuer · Restore " + f.stem[20:])[:120])
        return self.add_xml(lib, b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8"), "cues")

    # -- did Rekordbox take it?
    def check(self, lib):
        with self.lock:
            saves = [x for x in self.waiting()]
            if not saves:
                return self.public()
            wanted = self.wanted()
            ids = list(dict.fromkeys(i for x in saves if x["kind"] in ("cues", "grids") for i in x["ids"]))
            tracks = read_tracks(lib, ids) if ids else []
            now, names = {}, {}
            if tracks:
                for t in ET.fromstring(build_playlist_xml("x", tracks, lib.skip4).encode("utf-8")).find("COLLECTION"):
                    now[t.get("TrackID")] = (_marks(t), _grid(t))
                    names[t.get("TrackID")] = " – ".join(p for p in (t.get("Artist"), t.get("Name")) if p)
            lists = {}
            if any(x["kind"] in ("playlist", "order") for x in saves):
                lists = lib.playlist_ids({x["name"] for x in saves})
            for x in saves:
                x["checked"] = time.time()
                if x["kind"] in ("playlist", "order"):
                    have = lists.get(x["name"])
                    ok = have is not None and set(x["ids"]) <= have
                    x["state"] = "done" if ok else "waiting"
                    x["result"] = {"yes": x["n"] if ok else 0, "part": 0, "no": 0 if ok else x["n"], "issues": []}
                    continue
                res, issues = {"yes": 0, "part": 0, "no": 0, "gone": 0}, []
                for i in x["ids"]:
                    w = wanted.get(i)
                    if not w or w[0] != x["id"]:
                        continue  # a newer save has this track
                    if i not in now:
                        res["gone"] += 1
                        continue
                    b = (x.get("before") or {}).get(i)
                    before = ([tuple(m) for m in b[0]], tuple(b[1]) if b[1] else None) if b else ([], now[i][1])
                    st, why = compare_track(before, (_marks(w[1]), _grid(w[1])), now[i])
                    res[st] += 1
                    if why:
                        issues.append({"id": i, "name": names.get(i, ""), "why": why})
                res["issues"] = issues[:300]
                x["result"] = res
                x["state"] = "waiting" if res["gone"] and not res["yes"] + res["part"] + res["no"] else "done" if not res["no"] and not res["part"] else "part" if res["yes"] or res["part"] else "waiting"
            done = [x for x in self.items if x["state"] == "done"]
            for x in done[:-KEEP_DONE]:
                self._drop(x)
            for x in done:
                x["before"] = None
            self._index()
            self.compose(lib)
            return self.public()


def grid_suspects(lib):
    """Tracks Drop Cuer has cued whose MP3 type was mistimed by versions before 2.0, so their grid may sit about 50 ms early."""
    with lib.lock:
        db = lib.open()
        try:
            own = {str(getattr(q, "ContentID", "")) for q in db.get_cue() if OWN_CUE.match(str(getattr(q, "Comment", "") or ""))}
            found = []
            for c in db.get_content():
                if str(c.ID) not in own:
                    continue
                path = str(getattr(c, "FolderPath", "") or "")
                if path.lower().endswith(".mp3") and os.path.isfile(path) and mp3_encoder(path)[:4] in ("LAME", "Lavc", "Lavf"):
                    found.append(str(c.ID))
        finally:
            lib.close(db)
    return {"cued": len(own), "ids": found}


def playlist_path(p, by_id):
    parts, cur, seen = [str(p.Name or "")], p, set()
    while True:
        pid = str(getattr(cur, "ParentID", "root") or "root")
        if pid in ("root", "") or pid in seen or pid not in by_id:
            break
        seen.add(pid)
        cur = by_id[pid]
        parts.append(str(cur.Name or ""))
    return " / ".join(reversed(parts))


def playlist_contents(db, p):
    if _int(getattr(p, "Attribute", 0)) != 4:
        try:
            songs = sorted(p.Songs, key=lambda s: _int(getattr(s, "TrackNo", 0)))
            return [s.Content for s in songs if getattr(s, "Content", None) is not None]
        except Exception:
            pass
    return list(db.get_playlist_contents(p))


def content_to_track(db, c):
    beats = None
    try:
        ap = db.get_anlz_path(c, "DAT")
        if ap:
            beats = read_beatgrid(str(ap))
    except Exception:
        pass
    phrases = None
    try:
        ap = db.get_anlz_path(c, "EXT")
        if ap:
            phrases = read_phrases(str(ap))
    except Exception:
        pass
    cues = []
    try:
        try:
            rows = list(db.get_cue(ContentID=c.ID))
        except Exception:
            rows = list(getattr(c, "Cues", []) or [])
        for q in rows:
            in_ms = _num(getattr(q, "InMsec", None))
            if in_ms is None or in_ms < 0:
                continue
            out_ms = _num(getattr(q, "OutMsec", None))
            cues.append({
                "kind": _int(getattr(q, "Kind", 0)), "in_ms": in_ms,
                "out_ms": out_ms if out_ms and out_ms > 0 else None,
                "comment": str(getattr(q, "Comment", "") or ""),
            })
    except Exception:
        pass
    bpm = _num(getattr(c, "BPM", 0)) or 0.0
    if bpm > 1000:  # stored as BPM x 100
        bpm /= 100.0
    return {
        "id": str(c.ID), "title": str(getattr(c, "Title", "") or ""),
        "artist": _rel_name(c, "Artist"), "genre": _rel_name(c, "Genre"),
        "path": str(getattr(c, "FolderPath", "") or ""), "size": _int(getattr(c, "FileSize", 0)),
        "length": _num(getattr(c, "Length", 0)) or 0, "bpm": bpm,
        "added": _date(getattr(c, "DateCreated", None) or getattr(c, "created_at", None)),
        "beats": beats, "phrases": phrases, "cues": cues, "bitrate": _int(getattr(c, "BitRate", 0)),
    }


def detect_skip4(db):
    """Work out how this library numbers hot cues in the database.

    Memory cues are Kind 0 and hot cues count up from 1, but whether hot cue D is
    Kind 4 or 5 isn't documented. Looking at which Kind values your existing
    cues use settles it.
    """
    try:
        q = db.get_cue()
        try:
            ent = q.column_descriptions[0]["entity"]
            kinds = {_int(k) for (k,) in q.with_entities(ent.Kind).distinct()}
        except Exception:
            kinds = {_int(getattr(x, "Kind", 0)) for x in q}
    except Exception:
        return False
    if 4 in kinds:
        return False
    return bool(kinds & {5, 6, 7, 8, 9})


# --------------------------------------------------------------------------
# Local web server (127.0.0.1 only)
# --------------------------------------------------------------------------
def make_handler(lib, out_path, dog=None, health=None, cache=None, saves=None):
    saves = saves or SaveStore(out_path)

    class Handler(BaseHTTPRequestHandler):
        server_version = "DropCuer/" + VERSION
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def host_ok(self):
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            return host in ("127.0.0.1", "localhost")

        def send(self, code, body, ctype="application/json; charset=utf-8"):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def json(self, code, obj):
            self.send(code, json.dumps(obj))

        def do_GET(self):
            if not self.host_ok():
                return self.json(403, {"error": "Forbidden"})
            path = urllib.parse.urlsplit(self.path).path
            if dog:
                dog.ping()  # any request from the window means it's still open
            try:
                if path in ("/", "/index.html"):
                    return self.send(200, APP_HTML.read_bytes(), "text/html; charset=utf-8")
                if path == "/api/ping":
                    if dog:
                        dog.ping()
                    return self.json(200, {"app": "drop-cuer", "version": VERSION})
                if path == "/api/info":
                    return self.json(200, {"out": str(out_path), "version": VERSION})
                if path == "/api/playlists":
                    return self.json(200, {"playlists": lib.playlists()})
                if path.startswith("/api/playlist/"):
                    return self.json(200, lib.playlist(urllib.parse.unquote(path[len("/api/playlist/"):])))
                if path == "/api/health":
                    return self.json(200, health.status())
                if path == "/api/library":
                    return self.json(200, library_overview(lib, cache))
                if path == "/api/saves":
                    return self.json(200, {"saves": saves.public(), "backups": saves.list_backups()})
                if path == "/api/grid-suspects":
                    return self.json(200, grid_suspects(lib))
                if path == "/api/cue-candidates":
                    return self.json(200, cue_candidates(lib))
                if path.startswith("/api/kv/"):
                    key = re.sub(r"[^a-z0-9-]", "", path[len("/api/kv/"):].lower())[:40]
                    f = out_path.with_name(key + ".json")
                    try:
                        return self.send(200, f.read_bytes())
                    except OSError:
                        return self.json(200, None)
                if path.startswith("/api/track/"):
                    return self.json(200, track_xml(lib, urllib.parse.unquote(path[len("/api/track/"):])))
                if path.startswith("/api/audio/"):
                    return self.audio(urllib.parse.unquote(path[len("/api/audio/"):]))
                return self.json(404, {"error": "Not found"})
            except LibError as e:
                return self.json(500, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return None
            except Exception as e:
                logging.exception("Request failed: %s", path)
                return self.json(500, {"error": f"{type(e).__name__}: {e}"})

        def audio(self, tid):
            p = lib.paths.get(tid)
            if not p or not os.path.isfile(p):
                return self.json(404, {"error": "File not found on disk."})
            self.send_response(200)
            self.send_header("Content-Type", AUDIO_TYPES.get(Path(p).suffix.lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(os.path.getsize(p)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(p, "rb") as f:
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return None

        def do_POST(self):
            try:
                return self._post()
            except LibError as e:
                return self.json(500, {"error": str(e)})
            except ValueError:
                return self.json(400, {"error": "Couldn’t read that request."})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return None
            except Exception as e:
                logging.exception("Request failed: %s", self.path)
                return self.json(500, {"error": f"{type(e).__name__}: {e}"})

        def _post(self):
            if self.host_ok() and urllib.parse.urlsplit(self.path).path == "/api/bye":
                n = _int(self.headers.get("Content-Length"))
                if 0 < n < 4096:
                    self.rfile.read(n)
                if dog:
                    dog.bye()
                return self.send(204, b"", "text/plain")
            # The custom header means another website can't post here without a CORS preflight, which we never answer.
            if not self.host_ok() or self.headers.get("X-Drop-Cuer") != "1":
                return self.json(403, {"error": "Forbidden"})
            route = urllib.parse.urlsplit(self.path).path
            if route == "/api/health/start":
                n = _int(self.headers.get("Content-Length"))
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if 0 < n < 65536 else {}
                folders = [str(f) for f in (body.get("folders") or []) if isinstance(f, str)][:20]
                bad = [f for f in folders if not os.path.isdir(f)]
                if bad:
                    return self.json(400, {"error": f"Folder not found: {bad[0]}"})
                health.start(folders)
                return self.json(200, health.status())
            if route == "/api/vibe-cache":
                n = _int(self.headers.get("Content-Length"))
                if n <= 0 or n > MAX_SAVE:
                    return self.json(413, {"error": "Unexpected size."})
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                if body.get("clear"):
                    cache.clear()
                    return self.json(200, {"count": 0})
                if "label" in body:
                    cache.set_label(str(body.get("id", "")), body.get("label"))
                    return self.json(200, {"labels": dict(cache.labels)})
                if body.get("resetLabels"):
                    cache.load(); cache.labels = {}; cache.merge({})
                    return self.json(200, {"labels": {}})
                return self.json(200, {"count": cache.merge(body.get("items") or {})})
            if route.startswith("/api/kv/"):
                key = re.sub(r"[^a-z0-9-]", "", route[len("/api/kv/"):].lower())[:40]
                n = _int(self.headers.get("Content-Length"))
                if not key or n <= 0 or n > MAX_SAVE:
                    return self.json(400, {"error": "Bad request."})
                data = self.rfile.read(n)
                json.loads(data.decode("utf-8"))  # must be JSON
                f = out_path.with_name(key + ".json")
                f.parent.mkdir(parents=True, exist_ok=True)
                tmp = f.with_name(f.name + ".tmp"); tmp.write_bytes(data); os.replace(tmp, f)
                return self.json(200, {"ok": True})
            if route == "/api/tracks":
                n = _int(self.headers.get("Content-Length"))
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if 0 < n < MAX_SAVE else {}
                ids = [str(i) for i in (body.get("ids") or [])][:1000]
                if not ids:
                    return self.json(400, {"error": "No tracks picked."})
                try:
                    return self.json(200, tracks_xml(lib, ids, str(body.get("name") or "Cue fixes")[:120]))
                except LibError as e:
                    return self.json(500, {"error": str(e)})
            if route == "/api/save-playlist":
                n = _int(self.headers.get("Content-Length"))
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if 0 < n < MAX_SAVE else {}
                ids = [str(i) for i in (body.get("ids") or [])][:5000]
                name = str(body.get("name") or "Drop Cuer")[:120]
                if not ids:
                    return self.json(400, {"error": "No tracks to save."})
                try:
                    item = saves.add_playlist(lib, name, ids)
                except OSError as e:
                    return self.json(500, {"error": f"Couldn’t write {out_path}: {e}"})
                return self.json(200, {"path": str(out_path), "count": item["n"]})
            if route in ("/api/saves/check", "/api/saves/remove", "/api/backups/restore"):
                n = _int(self.headers.get("Content-Length"))
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if 0 < n < 65536 else {}
                if route == "/api/saves/check":
                    saves.check(lib)
                elif route == "/api/saves/remove":
                    saves.remove(lib, str(body.get("id", "")))
                else:
                    saves.restore(lib, body.get("file", ""))
                return self.json(200, {"saves": saves.public(), "backups": saves.list_backups()})
            if route == "/api/health/export":
                n = _int(self.headers.get("Content-Length"))
                if n <= 0 or n > MAX_SAVE:
                    return self.json(413, {"error": "Unexpected file size."})
                data = self.rfile.read(n)
                dest = out_path.with_name("missing-tracks.csv")
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(b"\xef\xbb\xbf" + data)  # BOM so Excel reads accents correctly
                except OSError as e:
                    return self.json(500, {"error": f"Couldn’t write {dest}: {e}"})
                return self.json(200, {"path": str(dest)})
            if route != "/api/save":
                return self.json(404, {"error": "Not found"})
            n = _int(self.headers.get("Content-Length"))
            if n <= 0 or n > MAX_SAVE:
                return self.json(413, {"error": "Unexpected file size."})
            data = self.rfile.read(n)
            if not data.lstrip().startswith(b"<?xml") or b"<DJ_PLAYLISTS" not in data[:4000]:
                return self.json(400, {"error": "That doesn’t look like a Rekordbox XML file."})
            kind = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("kind", ["cues"])[0]
            try:
                item, backup = saves.add_xml(lib, data, kind if kind in ("cues", "grids", "order") else "cues")
            except ET.ParseError:
                return self.json(400, {"error": "That doesn’t look like a Rekordbox XML file."})
            except OSError as e:
                return self.json(500, {"error": f"Couldn’t write {out_path}: {e}"})
            print(f"  Saved {out_path}")
            return self.json(200, {"path": str(out_path), "id": item["id"], "backup": backup, "waiting": len(saves.waiting())})

    return Handler


class Watchdog:
    """In app mode, stop the server once the Drop Cuer window has gone."""

    def __init__(self):
        self.start = self.last = time.time()
        self.bye_at = None

    def ping(self):
        self.last = time.time()

    def bye(self):
        self.bye_at = time.time()

    def run(self, srv):
        while True:
            time.sleep(2)
            now = time.time()
            closed = self.bye_at is not None and self.last <= self.bye_at and now - self.bye_at > BYE_GRACE
            silent = now - self.last > PING_TIMEOUT and now - self.start > STARTUP_GRACE
            if closed or silent:
                logging.info("Window closed, stopping.")
                srv.shutdown()
                return


def find_app_browser():
    """Edge or Chrome, which can open a page as its own app window."""
    cands = []
    if os.name == "nt":
        for base in filter(None, [os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")]):
            cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                      os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    elif sys.platform == "darwin":
        cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    else:
        cands += [shutil.which(n) or "" for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")]
    return next((c for c in cands if c and os.path.isfile(c)), None)


def open_window(url, app=True):
    exe = find_app_browser() if app else None
    if exe:
        try:
            flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            subprocess.Popen([exe, f"--app={url}", "--window-size=1320,920"], creationflags=flags,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(url)


def already_running(port):
    """If Drop Cuer is already running, return its address."""
    import urllib.request
    url = f"http://127.0.0.1:{port}/"
    try:
        with urllib.request.urlopen(url + "api/ping", timeout=1) as r:
            if json.loads(r.read().decode("utf-8")).get("app") == "drop-cuer":
                return url
    except Exception:
        pass
    return None


def serve(lib, out_path, port=DEFAULT_PORT, open_browser=True, app=False):
    if not APP_HTML.is_file():
        sys.exit(f"app.html is missing. Keep it in the same folder as {Path(__file__).name}.")
    if app:
        running = already_running(port)
        if running:
            open_window(running)
            return
    dog = Watchdog() if app else None
    handler = make_handler(lib, out_path, dog, HealthScan(lib), VibeCache(out_path.with_name("vibe-cache.json")))
    srv = None
    for p in range(port, port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), handler)
            break
        except OSError:
            continue
    if srv is None:
        sys.exit("Couldn’t find a free port to run on.")
    srv.daemon_threads = True
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"\n  Drop Cuer {VERSION} is running at {url}")
    print(f"  Cues are saved to {out_path}")
    print("  Close this window to stop.\n")
    if dog:
        threading.Thread(target=dog.run, args=(srv,), daemon=True).start()
    if open_browser:
        threading.Timer(0.4, lambda: open_window(url, app)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")
    finally:
        srv.server_close()


def check(lib):
    print(f"Drop Cuer {VERSION} · Python {sys.version.split()[0]} · {sys.platform}")
    try:
        pls = lib.playlists()
    except LibError as e:
        print("Problem:", e)
        return 1
    print(f"pyrekordbox {lib.info.get('pyrekordbox', '?')} · {len(pls)} playlists. Newest first:")
    for p in pls[:8]:
        n = p["count"]
        print(f"  {p['path']}  ({'?' if n is None else n} track{'' if n == 1 else 's'})")
    if not pls:
        return 0
    try:
        res = lib.playlist(pls[0]["id"])
    except LibError as e:
        print("Problem:", e)
        return 1
    tracks = ET.fromstring(res["xml"].encode("utf-8")).find("COLLECTION").findall("TRACK")
    print(f"\nNewest playlist “{res['name']}”: {len(tracks)} tracks, {len(res['missing'])} files not found, "
          f"{len(res['nogrid'])} with no beat grid")
    for t in tracks[:5]:
        grid = "yes" if t.find("TEMPO") is not None else "NO"
        print(f"  {t.get('Artist')} - {t.get('Name')} | {t.get('AverageBpm')} BPM | grid {grid} | "
              f"{len(t.findall('POSITION_MARK'))} cues already")
    print(f"\nHot cue numbering in this library: {'D is Kind 5' if lib.skip4 else 'D is Kind 4'}")
    return 0


SHORTCUT_PS = r"""
$s = New-Object -ComObject WScript.Shell
foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
  $l = $s.CreateShortcut((Join-Path $d 'Drop Cuer.lnk'))
  $l.TargetPath = $env:DC_TARGET
  $l.Arguments = $env:DC_ARGS
  $l.WorkingDirectory = $env:DC_DIR
  $l.IconLocation = $env:DC_ICON
  $l.Description = 'Find the drops and set cue points for Rekordbox'
  $l.Save()
}
"""


def install():
    me = Path(__file__).resolve()
    print("Installing pyrekordbox, which reads your Rekordbox library...")
    if subprocess.call([sys.executable, "-m", "pip", "install", "--upgrade", "pyrekordbox"]) != 0:
        print("\nCouldn’t install pyrekordbox. Check your internet connection and try again.")
        return 1
    if os.name != "nt":
        print(f"\nDone. Start Drop Cuer with:  python3 \"{me}\" --app")
        return 0
    pyw = Path(sys.executable).with_name("pythonw.exe")
    target = pyw if pyw.is_file() else Path(sys.executable)
    env = dict(os.environ, DC_TARGET=str(target), DC_ARGS=f'"{me}" --app', DC_DIR=str(HERE), DC_ICON=str(HERE / "dropcuer.ico"))
    r = subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", SHORTCUT_PS], env=env)
    if r != 0:
        print("\nCouldn’t create the shortcuts, but Drop Cuer is installed.")
    else:
        print("\nDone. Drop Cuer is on your desktop and in the Start menu. Opening it now...")
    subprocess.Popen([str(target), str(me), "--app"], cwd=str(HERE))
    return 0


def main():
    ap = argparse.ArgumentParser(description="Find drops in a Rekordbox playlist and write cue points for import.")
    ap.add_argument("--out", default=os.environ.get("DROPCUER_OUT") or str(DEFAULT_OUT), help="where to write drop-cuer.xml")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-browser", action="store_true", help="don’t open the browser")
    ap.add_argument("--check", action="store_true", help="print what can be read from Rekordbox, then exit")
    ap.add_argument("--app", action="store_true", help="open in its own window and stop when it closes")
    ap.add_argument("--install", action="store_true", help="install pyrekordbox and add desktop and Start menu shortcuts")
    args = ap.parse_args()
    if args.install:
        sys.exit(install())
    out = Path(args.out).expanduser()
    if args.app or sys.stdout is None:  # no console window: log to a file next to the XML if we can
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            logging.basicConfig(level=logging.INFO, filename=str(out.parent / "drop-cuer.log"), filemode="w",
                                format="%(asctime)s %(message)s")
        except OSError:
            logging.basicConfig(level=logging.CRITICAL + 1, handlers=[logging.NullHandler()])
    else:
        logging.basicConfig(level=logging.WARNING, format="  %(message)s")
    logging.getLogger("pyrekordbox").setLevel(logging.ERROR)
    lib = RekordboxLibrary()
    if args.check:
        sys.exit(check(lib))
    serve(lib, out, args.port, not args.no_browser, args.app)


def show_error(msg):
    """With no console window, a crash would be invisible, so show it in a message box."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Drop Cuer", 0x10)
            return
        except Exception:
            pass
    print(msg, file=sys.stderr or sys.__stderr__)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        show_error(f"Drop Cuer couldn’t start.\n\n{type(e).__name__}: {e}")
        raise
