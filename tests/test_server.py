"""Saves, backups and the import check, without a browser."""
import json
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import pytest

import dropcuer
from fake_rekordbox import import_xml, read_library


def call(url, path, body=None, raw=None, headers=None):
    data = raw if raw is not None else None if body is None else json.dumps(body).encode()
    h = {"X-Drop-Cuer": "1", "Content-Type": "application/json"} if headers is None else headers
    with urllib.request.urlopen(urllib.request.Request(url + path.lstrip("/"), data=data, headers=h), timeout=20) as r:
        return json.loads(r.read())


def save(server, ids, name="Batch", kind="cues", at=30.0, first=None, bpm=174.0):
    """A save the way the page writes one: each track with one new memory cue at `at`."""
    coll = "".join(f'<TRACK TrackID="{i}" Name="t"><TEMPO Inizio="{first if first is not None else 0.25}" Bpm="{bpm:.2f}" Metro="4/4" Battito="1"/>'
                   + ('' if kind != "cues" else f'<POSITION_MARK Name="Drop 1" Type="0" Start="{at:.3f}" Num="-1"/>') + '</TRACK>' for i in ids)
    keys = "".join(f'<TRACK Key="{i}"/>' for i in ids)
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="{len(ids)}">{coll}</COLLECTION>'
           f'<PLAYLISTS><NODE Type="0" Name="ROOT" Count="1"><NODE Name="Drop Cuer · {name}" Type="1" KeyType="0" Entries="{len(ids)}">{keys}</NODE></NODE></PLAYLISTS></DJ_PLAYLISTS>')
    return call(server.url, f"/api/save?kind={kind}", raw=xml.encode())


def out(server):
    root = ET.parse(server.out).getroot()
    return {t.get("TrackID"): t for t in root.find("COLLECTION")}, {n.get("Name"): [k.get("Key") for k in n] for n in root.iter("NODE") if n.get("Type") == "1"}


def test_a_second_save_keeps_the_first(server):
    save(server, ["101", "105"], "One")
    r = save(server, ["106"], "Two")
    assert r["waiting"] == 2
    tracks, lists = out(server)
    assert set(tracks) == {"101", "105", "106"}
    assert lists == {"Drop Cuer · Two": ["106"], "Drop Cuer · One": ["101", "105"]}


def test_saving_the_same_playlist_again_replaces_it(server):
    save(server, ["101"], "One", at=30)
    save(server, ["101"], "One", at=40)
    tracks, lists = out(server)
    assert list(lists) == ["Drop Cuer · One"] and [m.get("Start") for m in tracks["101"].findall("POSITION_MARK")] == ["40.000"]


def test_newest_save_of_a_track_wins(server):
    save(server, ["101", "105"], "One", at=30)
    save(server, ["101"], "Two", at=40)
    tracks, _ = out(server)
    assert tracks["101"].find("POSITION_MARK").get("Start") == "40.000" and tracks["105"].find("POSITION_MARK").get("Start") == "30.000"


def test_playlist_saves_carry_the_cues_tracks_already_have(server):
    """Import Playlist must never be able to blank a track, so the file always holds its current cues and grid."""
    call(server.url, "/api/save-playlist", {"name": "Drop Cuer · Mix", "ids": ["106", "101"]})
    tracks, lists = out(server)
    assert lists["Drop Cuer · Mix"] == ["106", "101"]
    assert len(tracks["106"].findall("POSITION_MARK")) == 5 and tracks["106"].find("TEMPO") is not None


def test_import_check_when_everything_arrives(server):
    save(server, ["101", "106"], "One")
    assert call(server.url, "/api/saves/check", {})["saves"][0]["state"] == "waiting"
    import_xml(server.file, server.out)
    s = call(server.url, "/api/saves/check", {})["saves"][0]
    assert s["state"] == "done" and s["result"]["yes"] == 2
    assert out(server)[1] == {}   # nothing left waiting


def test_import_check_spots_old_cues_left_behind(server):
    save(server, ["106", "101"], "One")
    import_xml(server.file, server.out, keep_old=True)
    s = call(server.url, "/api/saves/check", {})["saves"][0]
    assert s["state"] == "part" and s["result"]["issues"] == [{"id": "106", "name": "Test Artist – Own Cues", "why": [["old", 5]]}]


def test_import_check_spots_a_grid_that_did_not_change(server):
    save(server, ["105", "101"], "One", kind="cues", first=0.25)   # 105's grid is 30 ms late, so this moves it
    import_xml(server.file, server.out, skip_grid=("105",))
    s = call(server.url, "/api/saves/check", {})["saves"][0]
    assert s["state"] == "part" and s["result"]["issues"][0]["why"] == [["grid", 1]]


def test_playlist_import_is_noticed(server):
    call(server.url, "/api/save-playlist", {"name": "Drop Cuer · Mix", "ids": ["106", "101"]})
    import_xml(server.file, server.out, playlist="Drop Cuer · Mix")
    assert call(server.url, "/api/saves/check", {})["saves"][0]["state"] == "done"


def test_backup_then_restore_puts_everything_back(server):
    before = read_library(server.file)["106"]
    r = save(server, ["106"], "One", at=30, first=0.40)
    assert r["backup"]
    import_xml(server.file, server.out)
    assert [c["ms"] for c in read_library(server.file)["106"]["cues"]] == [30000]
    call(server.url, "/api/saves/check", {})
    b = call(server.url, "/api/saves")["backups"]
    call(server.url, "/api/backups/restore", {"file": b[-1]["file"]})
    import_xml(server.file, server.out)
    after = read_library(server.file)["106"]
    assert sorted((c["kind"], c["ms"], c["name"]) for c in after["cues"]) == sorted((c["kind"], c["ms"], c["name"]) for c in before["cues"])
    assert dropcuer.read_beatgrid(str(server.root / "anlz" / "106.DAT"))[0][2] == 250


def test_removing_a_save_takes_it_out_of_the_file(server):
    a = save(server, ["101"], "One")
    save(server, ["105"], "Two")
    call(server.url, "/api/saves/remove", {"id": a["id"]})
    assert set(out(server)[0]) == {"105"}


def test_saves_survive_a_restart(server):
    save(server, ["101"], "One")
    again = dropcuer.SaveStore(server.out)
    assert [x["name"] for x in again.public()] == ["Drop Cuer · One"]


def test_first_run_after_updating_keeps_the_old_file(server):
    server.out.parent.mkdir(parents=True, exist_ok=True)
    server.out.write_text('<?xml version="1.0"?><DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="1"><TRACK TrackID="101"><TEMPO Inizio="0.25" Bpm="174.00" Metro="4/4" Battito="1"/><POSITION_MARK Name="Drop 1" Type="0" Start="30" Num="-1"/></TRACK></COLLECTION>'
                          '<PLAYLISTS><NODE Type="0" Name="ROOT"><NODE Name="Drop Cuer · Before" Type="1" KeyType="0"><TRACK Key="101"/></NODE></NODE></PLAYLISTS></DJ_PLAYLISTS>', encoding="utf-8")
    save(server, ["105"], "New")
    assert set(out(server)[1]) == {"Drop Cuer · Before", "Drop Cuer · New"}
    states = lambda: {x["name"]: x["state"] for x in call(server.url, "/api/saves/check", {})["saves"]}
    assert states() == {"Drop Cuer · Before": "waiting", "Drop Cuer · New": "waiting"}
    lib = json.loads(server.file.read_text())
    lib["tracks"][0]["cues"] = [{"kind": 0, "ms": 30000, "name": "Drop 1"}]
    server.file.write_text(json.dumps(lib))
    assert states() == {"Drop Cuer · Before": "done", "Drop Cuer · New": "waiting"}


def test_tracks_an_old_version_may_have_mistimed(server):
    assert call(server.url, "/api/grid-suspects") == {"cued": 1, "ids": ["109"]}


def test_other_websites_cannot_write(server):
    for h in ({}, {"Content-Type": "application/json"}):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(server.url, "/api/saves/remove", {"id": "x"}, headers=h)
        assert e.value.code == 403


@pytest.mark.parametrize("name", ["../../library.json", "..\\x.xml", "nope.xml"])
def test_restore_only_reads_the_backups_folder(server, name):
    with pytest.raises(urllib.error.HTTPError):
        call(server.url, "/api/backups/restore", {"file": name})


def test_tracks_deleted_from_rekordbox_do_not_count_as_imported(server):
    save(server, ["101", "105"], "One")
    lib = json.loads(server.file.read_text())
    lib["tracks"] = [t for t in lib["tracks"] if t["id"] not in ("101", "105")]
    for p in lib["playlists"]:
        p["tracks"] = [t for t in p["tracks"] if t not in ("101", "105")]
    server.file.write_text(json.dumps(lib))
    s = call(server.url, "/api/saves/check", {})["saves"][0]
    assert s["state"] == "waiting" and s["result"]["gone"] == 2
