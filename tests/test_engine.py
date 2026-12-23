"""The listening part: timing, grids and drops, run in a real browser on audio where the answers are known."""
import pytest

from fake_rekordbox import LAME_LATE, LAVC_LATE, bar_time

ROW = """id => { const r = __dropCuer.state.rows.find(r => r.id === id), t = d => d == null ? null : r.bars[d];
  return { off: r.off, ms: r.fit && r.fit.ms, beats: r.fit && r.fit.beats, changed: r.fit && r.fit.changed, src: r.gridSrc, first: r.bars[0], d1: t(r.d1), d2: t(r.d2), b1: r.d1, b2: r.d2, lvl: r.lvl, hint: r.fit && r.fit.hint, ph: !!r.phrases, status: r.status, err: r.err }; }"""


@pytest.fixture
def page(open_app):
    return open_app()


def test_mp3_clock_matches_rekordbox(page):
    assert page.evaluate(ROW, "101")["off"] == 0
    assert page.evaluate(ROW, "102")["off"] == pytest.approx(LAME_LATE, abs=.0005)
    assert page.evaluate(ROW, "103")["off"] == pytest.approx(LAVC_LATE, abs=.0005)


@pytest.mark.parametrize("tid", ["101", "102", "103"])
def test_correct_grids_are_left_alone(page, tid):
    r = page.evaluate(ROW, tid)
    assert not r["changed"] and r["src"] == "rekordbox" and not r["hint"], r


def test_grid_a_beat_out_goes_back_to_the_kick(page):
    r = page.evaluate(ROW, "104")
    assert r["beats"] == -1 and r["src"] == "auto"


def test_late_grid_is_pulled_back(page):
    r = page.evaluate(ROW, "105")
    assert r["beats"] == 0 and r["ms"] == pytest.approx(-30, abs=5)


@pytest.mark.parametrize("tid,late", [("101", 0), ("102", LAME_LATE), ("103", LAVC_LATE), ("104", LAME_LATE), ("105", 0)])
def test_drops_land_where_they_should(page, tid, late):
    r = page.evaluate(ROW, tid)
    assert r["d1"] == pytest.approx(bar_time(174, 33) + late, abs=.012), r
    assert r["d2"] == pytest.approx(bar_time(174, 81) + late, abs=.012), r
    assert r["lvl"] == 2


def test_phrases_reach_the_page(page):
    assert page.evaluate(ROW, "101")["ph"] and not page.evaluate(ROW, "102")["ph"]


def test_cues_you_set_say_where_the_drops_are(page):
    bar = 240 / 174
    f = "([t, bar, g]) => dropsFromCues(t, bar, g)"
    at = lambda *bars: [(b - 1) * bar for b in bars]
    assert page.evaluate(f, [at(17, 33, 65, 81), bar, "dnb"])["drops"] == pytest.approx(at(33, 81))
    assert page.evaluate(f, [at(1, 9, 25), bar, "dnb"])["drops"] == pytest.approx(at(25))      # 9 -> 25 is the pair; 1 is on its own
    assert page.evaluate(f, [at(1, 17, 33, 49, 65, 81), bar, "dnb"]) == {"even": True}          # evenly spaced right through
    assert page.evaluate(f, [at(33), bar, "dnb"]) is None


def test_learning_beats_nothing_when_there_is_nothing_to_learn(page):
    """Tracks whose drops the built-in finder already gets right: learning must not make it worse, and must stay fast."""
    r = page.evaluate("""() => { const a = __dropCuer.state.rows.filter(r => r.status === 'done' && r.d2 != null), T = [];
      for (let i = 0; i < 40; i++) { const r = a[i % a.length]; T.push({ E: r.E, L: r.L, group: 'dnb', ph: null, u1: r.d1, u2: r.d2 }); } return trainDrops(T); }""")
    assert r["before"]["all"] == 1 and r["after"]["all"] == 1 and r["n"] == 40


def test_workers_and_page_give_the_same_answer(page):
    same = page.evaluate("""async () => { const r = __dropCuer.state.rows.find(r => r.id === '102');
      const job = () => ({ data: Float32Array.from({ length: 44100 * 60 }, (_, i) => Math.sin(i / 20) * ((i % 15206) < 3000 ? 1 : .1)), sr: 44100, off: .0512, bars: Array.from(r.rb.bars), rb: { bpm: 174, first: r.rb.bars[0] }, check: true, quality: true });
      const a = analyseTrack(job()), w = new Worker(URL.createObjectURL(new Blob([document.querySelector('#engine').textContent])));
      const b = await new Promise(res => { w.onmessage = e => res(e.data.r); w.postMessage({ id: 1, job: job() }); });
      return a.dur === b.dur && a.fr.L.every((v, i) => v === b.fr.L[i]) && JSON.stringify(a.fit) === JSON.stringify(b.fit) && JSON.stringify(a.q) === JSON.stringify(b.q); }""")
    assert same
