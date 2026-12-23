"""A stand-in for Rekordbox: made-up tracks with known drops, the analysis files Rekordbox would write for them,
and a tiny database with the same shape as pyrekordbox's. Nothing here comes from a real library.
"""
import datetime
import json
import struct
import subprocess
import types
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

SR = 44100
LAME_LATE = (1152 + 1105) / SR   # how much later Rekordbox puts everything in a LAME-tagged MP3 than a browser does (51 ms)
LAVC_LATE = 1105 / SR            # the same for MP3s made with ffmpeg (25 ms)


# --------------------------------------------------------------------------
# Audio
# --------------------------------------------------------------------------
def _hit(freq, secs, decay, noise=0.0, seed=1):
    t = np.arange(int(secs * SR)) / SR
    env = np.exp(-t * decay)
    tone = np.sin(2 * np.pi * freq * t * (1 + 1.5 * np.exp(-t * 60))) if freq else 0
    n = np.random.default_rng(seed).standard_normal(len(t)) if noise else 0
    return ((1 - noise) * tone + noise * n) * env


def make_audio(bpm, sections, garage=False, start=0.25, seed=1):
    """sections: [(bars, level)], level 'intro', 'build', 'drop' or 'break'. Returns mono float audio; bar 1 begins at `start`."""
    beat = 60 / bpm
    bars = sum(n for n, _ in sections)
    x = np.zeros(int((start + bars * 4 * beat + 1) * SR))

    def put(at, s, gain):
        i = int(round((start + at) * SR))
        x[i:i + len(s)] += gain * s[:max(0, len(x) - i)]

    kick, snare, hat = _hit(52, .22, 14), _hit(190, .16, 24, .75), _hit(0, .05, 90, 1.0)
    t4 = np.arange(int(4 * beat * SR)) / SR
    notes = [49.0, 49.0, 58.3, 43.7]
    bar = 0
    for n, level in sections:
        for k in range(n):
            b = bar * 4 * beat
            for q in range(8):
                put(b + (q + .5) * beat / 2, hat, .10 if level != "break" else .03)
            if level != "break":
                hits = [0, 1, 2, 3] if garage else [0, 2.5]
                for h in hits:
                    put(b + h * beat, kick, .75 if level == "drop" else .45)
                for h in (1, 3):
                    put(b + h * beat, snare, .5 if level == "drop" else .3)
            f = notes[k % 4]
            if level == "drop":
                sub = np.sin(2 * np.pi * f * t4) * .55
                growl = np.sign(np.sin(2 * np.pi * f * 4 * t4)) * (.10 + .08 * np.sin(2 * np.pi * 4 / beat * t4 / 4))
                put(b, (sub + growl) * np.minimum(1, (len(t4) - np.arange(len(t4))) / 400), 1)
            elif level in ("break", "build"):
                pad = (np.sin(2 * np.pi * 220 * t4) + np.sin(2 * np.pi * 277 * t4)) * (.05 + (.05 * k / n if level == "build" else 0))
                put(b, pad, 1)
            bar += 1
    x += np.random.default_rng(seed).standard_normal(len(x)) * .0008
    return (x / np.abs(x).max() * .9).astype(np.float32)


def write_wav(path, x):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((x * 32767).astype("<i2").tobytes())


def _crc16(data):
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c


def write_mp3(path, x, encoder="Lavc"):
    """An MP3 as ffmpeg makes it, or relabelled the way the LAME program labels its own."""
    wav = Path(path).with_suffix(".tmp.wav")
    write_wav(wav, x)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-map_metadata", "-1", "-b:a", "320k", "-id3v2_version", "0", "-write_id3v1", "0", str(path)], check=True)
    wav.unlink()
    if encoder == "LAME":
        b = bytearray(Path(path).read_bytes())
        i = b.index(b"Info")
        flags = struct.unpack_from(">I", b, i + 4)[0]
        q = i + 8 + sum(n for bit, n in ((1, 4), (2, 4), (4, 100), (8, 4)) if flags & bit)
        b[q:q + 9] = b"LAME3.100"
        struct.pack_into(">H", b, q + 34, _crc16(b[:q + 34]))
        Path(path).write_bytes(b)


# --------------------------------------------------------------------------
# Analysis files
# --------------------------------------------------------------------------
def write_dat(path, bpm, first, seconds):
    """A .DAT file with a steady beat grid whose first downbeat is at `first` seconds."""
    per, beats, n = 60 / bpm, [], 0
    while first - per > 0:
        first, n = first - per, n - 1
    t = first
    while t < seconds:
        beats.append((n % 4 + 1, round(bpm * 100), round(t * 1000)))
        t, n = t + per, n + 1
    body = b"".join(struct.pack(">HHI", *b) for b in beats)
    tag = struct.pack(">4sIIIII", b"PQTZ", 24, 24 + len(body), 0, 0x80000, len(beats)) + body
    Path(path).write_bytes(struct.pack(">4sII", b"PMAI", 28, 28 + len(tag)) + bytes(16) + tag)
    return beats


def write_ext(path, phrases, end_beat):
    """A .EXT file with phrases [(beat from 1, kind)], mood 1 (kind 5 = Chorus)."""
    body = struct.pack(">H", 1) + bytes(6) + struct.pack(">H", end_beat) + bytes(4)
    body += b"".join(struct.pack(">HHH", i + 1, beat, kind) + bytes(18) for i, (beat, kind) in enumerate(phrases))
    tag = struct.pack(">4sIIIH", b"PSSI", 32, 18 + len(body), 24, len(phrases)) + body
    Path(path).write_bytes(struct.pack(">4sII", b"PMAI", 28, 28 + len(tag)) + bytes(16) + tag)


# --------------------------------------------------------------------------
# The library
# --------------------------------------------------------------------------
DNB = [(16, "intro"), (16, "build"), (32, "drop"), (8, "break"), (8, "build"), (32, "drop"), (8, "intro")]
UKG = [(16, "intro"), (8, "build"), (32, "drop"), (8, "break"), (8, "build"), (32, "drop"), (8, "intro")]


def bar_time(bpm, bar, start=0.25):
    return start + (bar - 1) * 240 / bpm


def build(root):
    """Write the whole made-up library under `root` and return its description (also saved as library.json)."""
    root = Path(root); (root / "music").mkdir(parents=True, exist_ok=True); (root / "anlz").mkdir(exist_ok=True)
    dnb, ukg = make_audio(174, DNB), make_audio(132, UKG, garage=True, start=.4, seed=2)
    D, U = bar_time(174, 33), bar_time(132, 25, .4)
    beat = 60 / 174
    D2, U2 = bar_time(174, 81), bar_time(132, 73, .4)
    mem = lambda *ts: [{"kind": 0, "ms": round(t * 1000), "name": ""} for t in ts]
    L, V = LAME_LATE, LAVC_LATE
    # id, title, file type, audio, bpm, genre, how far Rekordbox's grid is off, clock difference, cues
    specs = [
        ("101", "Right Grid", "wav", dnb, 174, "Drum & Bass", 0, 0, []),
        ("102", "Lame Timing", "LAME", dnb, 174, "Drum & Bass", 0, L, []),
        ("103", "Lavc Timing", "Lavc", dnb, 174, "Drum & Bass", 0, V, []),
        ("104", "Beat Off", "LAME", dnb, 174, "Drum & Bass", beat, L, mem(D + L + beat)),
        ("105", "Late Grid", "wav", dnb, 174, "Drum & Bass", .030, 0, []),
        ("106", "Own Cues", "wav", dnb, 174, "Drum & Bass", 0, 0, mem(bar_time(174, 17), D, bar_time(174, 65), D2) + [{"kind": 1, "ms": 9000, "name": "Vocal"}]),
        ("107", "Garage One", "wav", ukg, 132, "UK Garage", 0, 0, mem(U - 8 * 240 / 132, U, U2 - 8 * 240 / 132, U2)),
        ("108", "Gone Missing", None, None, 174, "Drum & Bass", 0, 0, []),
        ("109", "Old Version Cues", "LAME", dnb, 174, "Drum & Bass", -L, L, [{"kind": 0, "ms": round(bar_time(174, 17) * 1000), "name": "Drop 1 -16"}, {"kind": 0, "ms": round(D * 1000), "name": "Drop 1"}]),
    ]
    tracks = []
    for tid, title, kind, x, bpm, genre, off, late, cues in specs:
        path = root / "music" / (title + (".wav" if kind == "wav" else ".mp3"))
        secs = len(x) / SR if x is not None else 180
        if kind == "wav":
            write_wav(path, x)
        elif kind:
            write_mp3(path, x, kind)
        start = .4 if bpm == 132 else .25
        first = (start + late + off) % (240 / bpm)
        write_dat(root / "anlz" / (tid + ".DAT"), bpm, first, secs + late)
        t = {"id": tid, "title": title, "artist": "Test Artist", "genre": genre, "path": str(path), "bpm": bpm * 100, "length": round(secs),
             "bitrate": 1411 if kind == "wav" else 320, "size": path.stat().st_size if kind else 0, "cues": cues}
        if tid == "101":
            one = round((start - first) / (60 / bpm)) + 1
            write_ext(root / "anlz" / (tid + ".EXT"), [(max(1, one + 4 * b), k) for b, k in ((0, 1), (16, 2), (32, 5), (64, 3), (80, 5), (112, 6))], one + 480)
        tracks.append(t)
    lib = {"root": str(root), "tracks": tracks, "playlists": [
        {"id": "1", "name": "Old crate", "tracks": ["107", "106"], "at": 1},
        {"id": "2", "name": "New DnB", "tracks": ["101", "102", "103", "104", "105", "108"], "at": 2}], "history": [{"id": "9", "name": "Friday", "date": "2026-11-20", "tracks": ["101", "106", "102"]}]}
    (root / "library.json").write_text(json.dumps(lib), encoding="utf-8")
    return lib


class Obj(types.SimpleNamespace):
    def __getattr__(self, k):   # anything the tests don't model reads as empty, as unset columns do
        if k.startswith("__"):
            raise AttributeError(k)
        return None


class FakeDB:
    """The bits of pyrekordbox's MasterDatabase that Drop Cuer uses, read fresh from library.json each time."""
    file = None

    def __init__(self):
        self.lib = json.loads(Path(FakeDB.file).read_text(encoding="utf-8"))
        self.closed = False
        self.cues = [Obj(ContentID=t["id"], Kind=c["kind"], InMsec=c["ms"], OutMsec=-1, Comment=c["name"]) for t in self.lib["tracks"] for c in t["cues"]]
        self.content = {t["id"]: Obj(ID=t["id"], Title=t["title"], Artist=Obj(Name=t["artist"]), Genre=Obj(Name=t["genre"]), FolderPath=t["path"], BPM=t["bpm"],
                                     Length=t["length"], BitRate=t["bitrate"], FileSize=t["size"], DJPlayCount=0, KeyID=None, created_at=None, DateCreated="2026-11-01") for t in self.lib["tracks"]}

    def get_content(self, ID=None):
        return self.content.get(str(ID)) if ID is not None else list(self.content.values())

    def get_cue(self, ContentID=None):
        return [c for c in self.cues if ContentID is None or c.ContentID == str(ContentID)]

    def get_playlist(self):
        return [Obj(ID=p["id"], Name=p["name"], ParentID="root", Attribute=0, created_at=datetime.datetime(2026, 11, 1 + p["at"]), Songs=[Obj(TrackNo=i, Content=self.content[t], ContentID=t) for i, t in enumerate(p["tracks"])]) for p in self.lib["playlists"]]

    def get_history(self):
        return [Obj(ID=h["id"], Name=h["name"], Attribute=0, DateCreated=h["date"]) for h in self.lib["history"]]

    def get_history_songs(self):
        return [Obj(HistoryID=h["id"], TrackNo=i, ContentID=t) for h in self.lib["history"] for i, t in enumerate(h["tracks"])]

    def get_anlz_path(self, content, kind):
        p = Path(self.lib["root"]) / "anlz" / f"{content.ID}.{kind}"
        return str(p) if p.exists() else None

    def close(self):
        self.closed = True


def import_xml(lib_file, xml_file, playlist=None, keep_old=False, skip_grid=()):
    """What Import To Collection does: take each track's cues and grid from the XML. keep_old and skip_grid mimic an import
    that doesn't take everything. With `playlist`, also add that playlist, like Import Playlist."""
    lib = json.loads(Path(lib_file).read_text(encoding="utf-8"))
    root = ET.parse(xml_file).getroot()
    by_id = {t["id"]: t for t in lib["tracks"]}
    els = {t.get("TrackID"): t for t in root.find("COLLECTION")}
    node = next((n for n in root.iter("NODE") if n.get("Type") == "1" and (playlist is None or n.get("Name") == playlist)))
    ids = [k.get("Key") for k in node]
    if playlist:
        lib["playlists"].append({"id": str(100 + len(lib["playlists"])), "name": playlist, "tracks": ids, "at": 0})
    for i in ids:
        t, el = by_id[i], els[i]
        new = [{"kind": int(m.get("Num")) + 1, "ms": round(float(m.get("Start")) * 1000), "name": m.get("Name") or ""} for m in el.findall("POSITION_MARK")]
        t["cues"] = [c for c in t["cues"] if keep_old and all(abs(c["ms"] - n["ms"]) > 5 for n in new)] + new
        tempo = el.find("TEMPO")
        if i not in skip_grid:
            bpm = float(tempo.get("Bpm"))
            write_dat(Path(lib["root"]) / "anlz" / (i + ".DAT"), bpm, float(tempo.get("Inizio")) - (int(tempo.get("Battito")) - 1) * 60 / bpm, t["length"])
            t["bpm"] = round(bpm * 100)
    Path(lib_file).write_text(json.dumps(lib), encoding="utf-8")


def read_library(lib_file):
    return {t["id"]: t for t in json.loads(Path(lib_file).read_text(encoding="utf-8"))["tracks"]}
