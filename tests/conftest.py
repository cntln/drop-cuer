import json
import os
import shutil
import sys
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import dropcuer
import fake_rekordbox as fake

sys.modules["pyrekordbox"] = types.SimpleNamespace(MasterDatabase=fake.FakeDB, __version__="fake")


@pytest.fixture(scope="session")
def master(tmp_path_factory):
    root = tmp_path_factory.mktemp("library")
    fake.build(root)
    return root


@pytest.fixture
def lib(master, tmp_path):
    """A fresh copy of the made-up library (the audio itself is shared)."""
    shutil.copytree(master / "anlz", tmp_path / "anlz")
    d = json.loads((master / "library.json").read_text())
    d["root"] = str(tmp_path)
    f = tmp_path / "library.json"
    f.write_text(json.dumps(d))
    fake.FakeDB.file = f
    return types.SimpleNamespace(file=f, root=tmp_path, out=tmp_path / "out" / "drop-cuer.xml", lib=dropcuer.RekordboxLibrary(), tracks={t["id"]: t for t in d["tracks"]})


@pytest.fixture
def server(lib):
    handler = dropcuer.make_handler(lib.lib, lib.out, None, dropcuer.HealthScan(lib.lib), dropcuer.VibeCache(lib.out.with_name("vibe-cache.json")))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    lib.url = f"http://127.0.0.1:{srv.server_address[1]}/"
    yield lib
    srv.shutdown()
    srv.server_close()


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright
    exe = os.environ.get("CHROME") or next((p for p in ("/usr/bin/google-chrome", "/usr/bin/google-chrome-stable") if os.path.exists(p)), None)
    with sync_playwright() as p:
        where = {"executable_path": exe} if exe else {"channel": "chrome"}
        b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"], **where)
        yield b
        b.close()


@pytest.fixture
def context(browser):
    c = browser.new_context(viewport={"width": 1360, "height": 900}, color_scheme="dark")
    yield c
    c.close()


@pytest.fixture
def open_app(server, context):
    """Open the app as the desktop icon would. Fails the test if the page throws."""
    errors = []

    def go(hash_="", wait=True):
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server.url + hash_)
        if wait:
            page.wait_for_function("() => { const s = window.__dropCuer?.state; return s && s.rows.length && !s.running && s.rows.every(r => ['done', 'error', 'nofile'].includes(r.status)); }", timeout=90000)
        return page

    yield go
    assert not errors, errors
