"""The editor is only for this computer, and only for its own page."""

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from xw import server


@pytest.fixture
def port(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "MY_WORDS", tmp_path / "my_words.txt")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def request(port, method, path, body=None, **headers):
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    con.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
    status = con.getresponse().status
    con.close()
    return status


WORD = json.dumps({"word": "Testwort"})


def test_own_page_is_allowed(port):
    assert request(port, "GET", "/api/templates") == 200
    assert request(port, "POST", "/api/addword", WORD, Content_Type="application/json", Origin=f"http://127.0.0.1:{port}") == 200


def test_other_websites_are_refused(port, tmp_path):
    assert request(port, "POST", "/api/addword", WORD, Content_Type="application/json", Origin="http://evil.example") == 403
    assert request(port, "POST", "/api/addword", WORD, Content_Type="text/plain") == 403
    assert not (tmp_path / "my_words.txt").exists()


def test_dns_rebinding_is_refused(port):
    assert request(port, "GET", "/api/puzzles", Host="evil.example") == 403


def test_bad_body_gets_an_answer(port):
    assert request(port, "POST", "/api/addword", "{", Content_Type="application/json") == 500
