import gzip
from unittest.mock import MagicMock

import httpx

from agent.ingestion.eurlex.fetch import Fetcher


def _response(status, text=""):
    return httpx.Response(status, text=text, request=httpx.Request("GET", "http://x.test"))


def test_cache_hit_skips_network(tmp_path):
    (tmp_path / "A1.html.gz").write_bytes(gzip.compress("<p>κρυφό</p>".encode("utf-8")))
    client = MagicMock()

    assert Fetcher(tmp_path, client, delay=0).greek_html("A1") == "<p>κρυφό</p>"
    client.request.assert_not_called()


def test_reads_uncompressed_cache_from_before_compression(tmp_path):
    (tmp_path / "A1.html").write_text("<p>cached</p>", encoding="utf-8")
    client = MagicMock()

    assert Fetcher(tmp_path, client, delay=0).greek_html("A1") == "<p>cached</p>"
    client.request.assert_not_called()


def test_falls_back_to_html_and_caches(tmp_path):
    client = MagicMock()
    client.request.side_effect = [_response(404), _response(200, "<p>παλιό</p>")]
    fetcher = Fetcher(tmp_path, client, delay=0)

    assert fetcher.greek_html("32009R0001") == "<p>παλιό</p>"
    accepts = [c.kwargs["headers"]["Accept"] for c in client.request.call_args_list]
    assert accepts == ["application/xhtml+xml", "text/html"]
    assert client.request.call_args.kwargs["headers"]["Accept-Language"] == "ell"
    stored = gzip.decompress((tmp_path / "32009R0001.html.gz").read_bytes()).decode("utf-8")
    assert stored == "<p>παλιό</p>"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["32009R0001.html.gz"]  # no partials


def test_missing_in_both_formats_returns_none_and_remembers(tmp_path):
    client = MagicMock()
    client.request.side_effect = [_response(404), _response(406)]

    assert Fetcher(tmp_path, client, delay=0).greek_html("A1") is None
    assert Fetcher(tmp_path, MagicMock(), delay=0).greek_html("A1") is None  # no refetch
    assert client.request.call_count == 2


def test_retries_server_errors(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.ingestion.eurlex.http.time.sleep", lambda s: None)
    client = MagicMock()
    client.request.side_effect = [_response(503), _response(200, "ok")]

    assert Fetcher(tmp_path, client, delay=0).greek_html("A1") == "ok"


def test_old_acts_ask_for_html_first(tmp_path):
    client = MagicMock()
    client.request.return_value = _response(200, "<p>παλιό</p>")

    assert Fetcher(tmp_path, client, delay=0).greek_html("31995L0046") == "<p>παλιό</p>"
    [call] = client.request.call_args_list
    assert call.kwargs["headers"]["Accept"] == "text/html"


def test_prefetch_caches_everything_and_reports_failures(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.ingestion.eurlex.http.time.sleep", lambda s: None)

    def answer(method, url, headers):
        if url.endswith("BAD"):
            return _response(500)
        if url.endswith("GONE"):
            return _response(404)
        return _response(200, url.rsplit("/", 1)[1])

    client = MagicMock()
    client.request.side_effect = answer
    fetcher = Fetcher(tmp_path, client, delay=0)

    result = fetcher.prefetch(["32020R0001", "32020R0002", "BAD", "GONE"], workers=3)

    assert result.fetched == 2
    assert result.missing == ["GONE"]
    assert result.failed == ["BAD"]
    assert (tmp_path / "32020R0001.html.gz").exists()
    calls = client.request.call_count
    again = fetcher.prefetch(["32020R0001", "32020R0002", "GONE"], workers=3)
    assert client.request.call_count == calls  # all answered from cache
    assert (again.cached, again.fetched) == (3, 0)


def test_throttling_slows_every_worker_down(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.ingestion.eurlex.http.time.sleep", lambda s: None)
    monkeypatch.setattr("agent.ingestion.eurlex.fetch.time.sleep", lambda s: None)
    client = MagicMock()
    client.request.side_effect = [_response(429), _response(503), _response(200, "ok")]
    fetcher = Fetcher(tmp_path, client, delay=0.1)

    assert fetcher.greek_html("32020R0001") == "ok"
    assert fetcher.delay == 0.4  # doubled per throttled answer


def test_fetch_pdfs_caches_extracted_text_and_marks_acts_without_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.ingestion.eurlex.fetch.extract_pdf", lambda b: b.decode() + "!")
    client = MagicMock()
    client.request.side_effect = lambda method, url, headers: _response(200, url[-5:])
    fetcher = Fetcher(tmp_path, client, delay=0)

    result = fetcher.fetch_pdfs(
        {"A1": ["http://x/DOC_1", "http://x/DOC_2"], "A2": []}, workers=2, parsers=1
    )

    assert (result.fetched, result.missing, result.failed) == (1, ["A2"], [])
    assert fetcher.pdf_text("A1") == "DOC_1!\n\nDOC_2!"
    assert fetcher.pdf_text("A2") is None
    assert fetcher.has_pdf_answer("A1") and fetcher.has_pdf_answer("A2")
    assert not fetcher.has_pdf_answer("A3")


def test_html_missing_ids_lists_acts_still_needing_a_pdf_answer(tmp_path):
    for name in ["31997R0001.missing", "31997R0002.missing", "31997R0002.pdf.missing",
                 "31997R0003.html.gz", "31998R0001.missing"]:
        (tmp_path / name).touch()

    assert Fetcher(tmp_path, MagicMock()).html_missing_ids("31997") == ["31997R0001"]


_CHOICES = (
    '<html><body><ul><li title="manifestation">m<ul>'
    '<li title="item"><a href="http://x/m/DOC_2">b</a><ul>'
    '<li title="stream_order" id="streamOrder">5</li></ul></li>'
    '<li title="item"><a href="http://x/m/DOC_1">a</a><ul>'
    '<li title="stream_order" id="streamOrder">4</li></ul></li>'
    "</ul></li></ul></body></html>"
)


def test_multiple_choices_follows_the_first_document(tmp_path):
    client = MagicMock()
    client.request.side_effect = [_response(300, _CHOICES), _response(200, "<p>πράξη</p>")]

    assert Fetcher(tmp_path, client, delay=0).greek_html("32010D0016") == "<p>πράξη</p>"
    second = client.request.call_args_list[1]
    assert second.args[1] == "http://x/m/DOC_1"
    assert second.kwargs["headers"]["Accept"] == "application/xhtml+xml"


def test_forget_missing_drops_only_old_html_markers_of_the_given_acts(tmp_path):
    import os
    import time

    old = time.time() - 3 * 86400
    for name in ("NEW1.missing", "OLD1.missing", "OLD2.missing", "OLD1.pdf.missing"):
        (tmp_path / name).touch()
    for name in ("OLD1.missing", "OLD2.missing", "OLD1.pdf.missing"):
        os.utime(tmp_path / name, (old, old))

    forgotten = Fetcher(tmp_path, MagicMock(), delay=0).forget_missing(
        ["NEW1", "OLD1", "ABSENT"], older_than_days=1
    )

    # NEW1 was marked too recently to retry; OLD2 was not asked about; the
    # PDF marker belongs to eurlex-pdf and stays.
    assert forgotten == ["OLD1"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "NEW1.missing", "OLD1.pdf.missing", "OLD2.missing",
    ]
