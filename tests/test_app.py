"""The window itself: reviewing, saving, importing, and nothing getting lost on the way."""
import json
import time
import xml.etree.ElementTree as ET

import pytest

from fake_rekordbox import LAME_LATE, bar_time, import_xml, read_library

READY = "() => { const s = __dropCuer.state; return s.rows.length && !s.running && s.rows.every(r => ['done', 'error', 'nofile'].includes(r.status)); }"
ROWS = "() => Object.fromEntries(__dropCuer.state.rows.map(r => [r.id, { d1: r.d1, d2: r.d2, ok: !!r.ok, skip: r.skip, edited: r.edited, g: r.groupSet, src: r.gridSrc, first: r.bars && r.bars[0], ms: r.fit && r.fit.ms }]))"


def rows(page):
    return page.evaluate(ROWS)


def card(page, title):
    return page.locator("article.trk", has_text=title)


def pick(page, value):
    page.select_option("#plSel", value)
    page.wait_for_timeout(150)
    page.wait_for_function(READY, timeout=60000)


def saved_file(server, name, tries=30):
    f = server.out.with_name(name)
    for _ in range(tries):
        if f.exists():
            return json.loads(f.read_text())
        time.sleep(.1)
    raise AssertionError(name + " was never written")


def edit_some(page):
    card(page, "Right Grid").get_by_role("button", name="+8", exact=True).first.click()
    card(page, "Lame Timing").get_by_role("button", name="Leave out").click()
    c = card(page, "Lavc Timing"); c.get_by_role("button", name="Adjust").click(); c.get_by_role("button", name="+1 beat").click()
    card(page, "Beat Off").get_by_role("button", name="Undo").click()
    card(page, "Late Grid").hover()
    page.keyboard.press("Enter")
    card(page, "Late Grid").locator(".t-meta .chip").first.click()


def test_review_work_survives_closing_the_window(open_app, server):
    page = open_app(); edit_some(page); before = rows(page)
    assert before["101"]["edited"] and before["102"]["skip"] and before["103"]["src"] == "manual" and before["104"]["src"] == "rekordbox" and before["105"]["ok"] and before["105"]["g"]
    page.close(run_before_unload=False)   # straight after the last change, as if the window was shut
    saved_file(server, "review-2.json"); time.sleep(.4)
    page = open_app(); after = rows(page)
    for i in ("101", "102", "103", "104", "105"):
        assert {k: after[i][k] for k in ("d1", "d2", "ok", "skip", "edited", "g", "src")} == {k: before[i][k] for k in ("d1", "d2", "ok", "skip", "edited", "g", "src")}, i
    assert "5 tracks" in page.locator("#backNote").inner_text()
    page.get_by_role("button", name="Start fresh").click()
    fresh = rows(page)
    assert not any(fresh[i]["edited"] or fresh[i]["skip"] or fresh[i]["ok"] for i in fresh) and fresh["104"]["src"] == "auto" and page.locator("#backNote").is_hidden()


def test_switching_playlists_and_back_loses_nothing(open_app):
    page = open_app(); edit_some(page); before = rows(page)
    pick(page, "1")
    assert set(rows(page)) == {"106", "107"}
    t = time.time(); page.select_option("#plSel", "2"); page.wait_for_function("() => __dropCuer.state.plId === '2'"); page.wait_for_function(READY)
    assert rows(page) == before and time.time() - t < 3   # came straight back, no second analysis


def test_a_grid_changed_in_rekordbox_is_read_again(open_app, server):
    from fake_rekordbox import write_dat
    page = open_app()
    write_dat(server.root / "anlz" / "101.DAT", 174, .25 + .040, 180)
    page.click("#reloadBtn"); page.wait_for_timeout(300); page.wait_for_function(READY, timeout=60000)
    assert rows(page)["101"]["ms"] == pytest.approx(-40, abs=5)


def test_save_import_and_check(open_app, server):
    page = open_app()
    page.click("#saveBtn")
    page.wait_for_selector(".sv")
    assert "Not imported yet" in page.locator(".sv").first.inner_text()
    els = {t.get("TrackID"): t for t in ET.parse(server.out).getroot().find("COLLECTION")}
    marks = lambda i: sorted(float(m.get("Start")) for m in els[i].findall("POSITION_MARK"))
    assert set(els) == {"101", "102", "103", "104", "105"}
    assert marks("101") == pytest.approx([bar_time(174, b) for b in (17, 33, 65, 81)], abs=.002)
    assert marks("102") == pytest.approx([bar_time(174, b) + LAME_LATE for b in (17, 33, 65, 81)], abs=.012)
    assert float(els["102"].find("TEMPO").get("Inizio")) == pytest.approx(.301, abs=.001)   # Rekordbox's own grid, untouched
    # nothing imported yet
    page.get_by_role("button", name="Check import").click()
    page.wait_for_function("() => /doesn’t have any/.test(document.querySelector('#toast').textContent)")
    # Rekordbox imports it, and you come back to the window
    import_xml(server.file, server.out)
    page.get_by_role("button", name="Check import").click()
    page.wait_for_function("() => /In Rekordbox/.test(document.querySelector('.sv .pill').textContent)")
    lib = read_library(server.file)
    assert [c["name"] for c in lib["101"]["cues"]] == ["Drop 1 -16", "Drop 1", "Drop 2 -16", "Drop 2"]


def test_two_saves_wait_side_by_side(open_app):
    page = open_app()
    page.click("#saveBtn"); page.wait_for_selector(".sv")
    pick(page, "1"); page.click("#saveBtn")
    page.wait_for_function("() => document.querySelectorAll('.sv').length === 2")
    page.locator(".sv").first.get_by_role("button", name="Remove").click()
    page.wait_for_function("() => document.querySelectorAll('.sv').length === 1")


def test_partial_import_says_what_is_missing(open_app, server):
    page = open_app(); pick(page, "1"); page.click("#saveBtn"); page.wait_for_selector(".sv")
    import_xml(server.file, server.out, keep_old=True)
    lib = json.loads(server.file.read_text())   # one old cue the new ones should have replaced
    next(t for t in lib["tracks"] if t["id"] == "106")["cues"].pop()
    server.file.write_text(json.dumps(lib))
    page.get_by_role("button", name="Check import").click()
    page.wait_for_function("() => /Partly in/.test(document.querySelector('.sv').textContent)")
    page.locator(".sv summary").click()
    assert "Own Cues" in page.locator(".sv ul").inner_text() and "new cue isn’t there" in page.locator(".sv ul").inner_text()


def test_health_offers_the_tracks_an_old_version_mistimed(open_app, server):
    page = open_app("#health", wait=False)
    page.get_by_role("button", name="Check it in Cue batch").click(timeout=20000)
    page.wait_for_function("() => __dropCuer.state.plId === '__fixes'"); page.wait_for_function(READY, timeout=60000)
    r = rows(page)["109"]
    assert r["src"] == "auto" and r["ms"] == pytest.approx(51, abs=5)
    page.click("#saveBtn"); page.wait_for_selector(".sv")
    import_xml(server.file, server.out)
    ms = sorted(c["ms"] for c in read_library(server.file)["109"]["cues"])   # its old cues moved with the grid, no doubles
    assert ms == pytest.approx([1000 * (bar_time(174, b) + LAME_LATE) for b in (17, 33, 65, 81)], abs=12)


def test_accuracy_agrees_with_hand_cues_and_fixes_reopen(open_app, server):
    page = open_app("#tune", wait=False)
    page.wait_for_function("() => __dropCuer.acc.status === 'ready'", timeout=20000)
    page.click("#aRunBtn"); page.wait_for_function("() => !__dropCuer.acc.running && __dropCuer.acc.items.length >= 2", timeout=60000)
    tiles = page.locator("#aBody .tile").all_inner_texts()
    assert any("100%" in t and "drop 1" in t for t in tiles) and any("100%" in t and "drop 2" in t for t in tiles), tiles
    items = saved_file(server, "accuracy-set.json")["items"]
    assert all(set(i["E"]) == {"L", "B", "M", "H"} for i in items)


def test_learned_weights_are_used_and_can_be_undone(open_app, server):
    page = open_app()
    base = rows(page)
    # weights that always prefer the last possible bar for drop 2: silly, but easy to see
    m = page.evaluate("() => { const s = DROP_MODEL.second, w = s.w.map(() => 0); w[15] = 50; return { first: null, second: { w, m: s.m, s: s.s } }; }")
    server.out.with_name("drop-model.json").write_text(json.dumps({"model": m, "n": 99, "when": "2026-12-01"}))
    page.reload(); page.wait_for_function(READY, timeout=60000)
    assert rows(page)["101"]["d2"] > base["101"]["d2"]
    page.evaluate("() => { location.hash = '#tune'; }"); page.click('#navSeg [data-v="tune"]')
    page.wait_for_function("() => __dropCuer.acc.status === 'ready'")


def test_playback_starts_on_the_right_sample(open_app):
    """Pressing a cue must play the audio that's under it: Rekordbox's time, minus what the browser cuts off the start."""
    page = open_app()
    page.evaluate("""() => { window._starts = []; const s = AudioBufferSourceNode.prototype.start; AudioBufferSourceNode.prototype.start = function (...a) { window._starts.push(a[1]); return s.apply(this, a); }; }""")
    for title, late in (("Right Grid", 0), ("Lame Timing", LAME_LATE)):
        page.evaluate("() => { window._starts.length = 0; }")
        card(page, title).locator(".cue.drop").first.click()
        page.wait_for_function("() => window._starts.length > 0")
        assert page.evaluate("() => window._starts[0]") == pytest.approx(bar_time(174, 33), abs=.012), title
        page.keyboard.press("Escape"); page.evaluate("() => document.activeElement.blur()")


@pytest.mark.parametrize("view", ["cues", "wish", "vibe", "sets", "dd", "tune", "health"])
def test_every_page_opens(open_app, view):
    page = open_app()
    page.click(f'#navSeg [data-v="{view}"]'); page.wait_for_timeout(1200)
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1")
