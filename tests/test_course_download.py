"""download_course: course matching, parallel folder walk, inline content."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from requests.models import Response
from requests.structures import CaseInsensitiveDict

from smartschool_mcp import course_download as cd
from smartschool_mcp.core import ToolError
from smartschool_mcp.server import mcp


def _row(doc_id: int, name: str, mime: str, size: str, href: str) -> str:
    return f"""
<div class="smsc_cm_body_row" id="docID_{doc_id}">
  <div class="smsc_cm_body_row_block"
       style="background-image:url('/img/mime_{mime}/mime_{mime}_32.png');">
    <a class="smsc_cm_link smsc-download__link" href="/view/{doc_id}">{name}</a>
    <div class="smsc_cm_body_row_block_mime">{mime} - {size} - 2024-09-01 10:00</div>
    <a class="smsc-download__icon smsc-download__icon--download" href="{href}">dl</a>
  </div>
</div>"""


_ROOT = (
    """<html><body>
<div class="smsc_cm_body_row" id="folder_7">
  <a class="smsc_cm_link" href="/Documents/Index/Index/courseID/5/parentID/7/ssID/49">
    Theorie</a>
</div>"""
    + _row(101, "Cursus.pdf", "pdf", "1 KiB", "/dl/101")
    + _row(102, "Foto.png", "png", "1 KiB", "/dl/102")
    + """
<div class="smsc_cm_body_row" id="docID_103">
  <div class="smsc_cm_body_row_block"
       style="background-image:url('/img/mime_url/mime_url_32.png');">
    <a class="smsc_cm_link" href="#">Filmpje</a>
    <div class="smsc_cm_body_row_block_mime">url - 0 KiB - 2024-09-01 10:00</div>
    <div class="smsc_cm_body_row_block_inline"><a href="https://video.example/x">x</a></div>
  </div>
</div>
</body></html>"""
)
_THEORIE = (
    "<html><body>"
    + _row(201, "Samenvatting.txt", "txt", "1 KiB", "/dl/201")
    + "</body></html>"
)
_FILES = {
    "/dl/101": b"%PDF-1.4 cursus",
    "/dl/102": b"\x89PNG foto",
    "/dl/201": "samenvatting é".encode(),
}


def _response(body: bytes, content_type: str = "text/html") -> Response:
    response = Response()
    response.status_code = 200
    response._content = body
    response._content_consumed = True
    response.encoding = "utf-8"
    response.headers = CaseInsensitiveDict({"Content-Type": content_type})
    return response


COURSES = [
    SimpleNamespace(
        id=5, platform_id=49, name="NRT_5_LOP", teacher="Peeters", descr=""
    ),
    SimpleNamespace(id=6, platform_id=49, name="Wiskunde", teacher="Jans", descr=""),
    SimpleNamespace(id=7, platform_id=49, name="Wetenschappen", teacher="X", descr=""),
    SimpleNamespace(
        id=8, platform_id=49, name="Nederlandse taal", teacher="Y", descr=""
    ),
]


@pytest.fixture(autouse=True)
def _no_listing_cache() -> None:
    cd._listings.clear()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    fetched: list[str] = []

    def fetch(sess: Any, url: str, **kwargs: Any) -> Response:
        fetched.append(url)
        if url in _FILES:
            return _response(_FILES[url], "application/octet-stream")
        if "parentID/7" in url:
            return _response(_THEORIE.encode())
        if url.endswith("courseID/5/ssID/49"):
            return _response(_ROOT.encode())
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(cd, "_fetch", fetch)
    monkeypatch.setattr(cd, "_courses", lambda sess: COURSES)
    monkeypatch.setattr(cd, "session", MagicMock)
    return fetched


@pytest.mark.parametrize(
    ("query", "course_id"),
    [
        ("nrt", 5),
        ("NRT", 5),
        ("wiskunde", 6),
        ("wisk", 6),
        ("6", 6),
        ("wiskunde ", 6),
        ("wiskunda", 6),
        ("nt", 8),
    ],
)
def test_match_course(query: str, course_id: int) -> None:
    assert cd.match_course(COURSES, query).id == course_id


def test_unknown_course_lists_the_courses() -> None:
    with pytest.raises(ToolError, match=r"No courses match.*Wiskunde"):
        cd.match_course(COURSES, "geschiedenis")


def test_ambiguous_course_lists_the_candidates() -> None:
    with pytest.raises(ToolError, match=r"Several courses match.*Wiskunde.*Wetensch"):
        cd.match_course(COURSES, "w")


def test_downloads_the_whole_course_inline(fake: list[str]) -> None:
    result = cd.download("nrt")

    summary = result["structuredContent"]
    assert summary["course"]["name"] == "NRT_5_LOP"
    assert [(f["path"], f["name"]) for f in summary["files"]] == [
        ("", "Cursus.pdf"),
        ("", "Foto.png"),
        ("Theorie/", "Samenvatting.txt"),
    ]
    assert summary["links"] == [
        {"path": "", "name": "Filmpje", "url": "https://video.example/x"}
    ]
    assert summary["folders"] == 2
    content = result["content"]
    assert content[0]["type"] == "text"
    pdf, png, txt = content[1:]
    assert pdf["resource"]["mimeType"] == "application/pdf"
    assert base64.b64decode(pdf["resource"]["blob"]) == _FILES["/dl/101"]
    assert png == {
        "type": "image",
        "data": base64.b64encode(_FILES["/dl/102"]).decode(),
        "mimeType": "image/png",
    }
    assert txt["resource"]["text"] == "samenvatting é"
    assert txt["resource"]["uri"].startswith("smartschool://courses/5/documents/201/")


def test_document_filter_only_downloads_matching_files(fake: list[str]) -> None:
    result = cd.download("nrt", document="theorie")

    assert [f["name"] for f in result["structuredContent"]["files"]] == [
        "Samenvatting.txt"
    ]
    assert "/dl/101" not in fake


def test_no_matching_document_is_an_error(fake: list[str]) -> None:
    with pytest.raises(ToolError, match="No document"):
        cd.download("nrt", document="examen")


def test_size_budget_skips_files(
    fake: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_FILES, "/dl/101", b"x" * 700_000)
    monkeypatch.setitem(_FILES, "/dl/201", b"y" * 700_000)

    summary = cd.download("nrt", max_mb=1)["structuredContent"]

    assert len(summary["files"]) == 2
    assert summary["total_bytes"] <= 1024 * 1024
    assert [s["reason"] for s in summary["skipped"]] == ["over max_mb (1 MB)"]


def test_max_mb_is_capped() -> None:
    assert cd.HARD_MAX_MB * 1024 * 1024 < 512 * 1024 * 1024 // 4


def test_failed_file_is_reported_not_fatal(
    fake: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = cd._fetch

    def flaky(sess: Any, url: str, **kwargs: Any) -> Response:
        if url == "/dl/102":
            raise ConnectionError("reset")
        return real(sess, url, **kwargs)

    monkeypatch.setattr(cd, "_fetch", flaky)
    summary = cd.download("nrt")["structuredContent"]

    assert [f["name"] for f in summary["files"]] == ["Cursus.pdf", "Samenvatting.txt"]
    assert summary["errors"] == ["Foto.png: reset"]


def test_tool_is_registered_and_callable(fake: list[str]) -> None:
    reply = mcp.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "download_course", "arguments": {"course": "nrt"}},
        }
    )
    assert reply["result"]["isError"] is False
    assert len(reply["result"]["content"]) == 4


def test_fetch_falls_back_to_the_library_login(monkeypatch: pytest.MonkeyPatch) -> None:
    import requests

    login = _response(b"login")
    login.url = "https://school.smartschool.be/login"
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: login)
    sess = MagicMock()
    sess.get.return_value = _response(b"ok")

    assert cd._fetch(sess, "https://school.smartschool.be/dl/1").content == b"ok"
    sess.get.assert_called_once_with("https://school.smartschool.be/dl/1")


def test_fetch_reads_the_body_in_one_go(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    import requests

    ok = Response()
    ok.status_code = 200
    ok.url = "https://school.smartschool.be/dl/1"

    class Raw(io.BytesIO):
        def read(self, *args: Any, decode_content: bool = False) -> bytes:
            assert decode_content
            return super().read(*args)

    ok.raw = Raw(b"pdf bytes")
    seen: dict[str, Any] = {}

    def request(*args: Any, **kwargs: Any) -> Response:
        seen.update(kwargs)
        return ok

    monkeypatch.setattr(requests.Session, "request", request)
    sess = MagicMock()

    assert cd._fetch(sess, "https://school.smartschool.be/dl/1").content == b"pdf bytes"
    assert seen["stream"] is True
    sess.get.assert_not_called()


def test_folder_listings_are_reused(fake: list[str]) -> None:
    cd.download("nrt")
    listed = [u for u in fake if "/dl/" not in u]
    fake.clear()

    cd.download("nrt")

    assert len(listed) == 2
    assert all("/dl/" in u for u in fake)


def test_warm_fetches_the_course_list(monkeypatch: pytest.MonkeyPatch) -> None:
    sess = MagicMock()
    sess._mcp_courses = None
    sess._mcp_pool_mounted = False
    monkeypatch.setattr(cd, "session", lambda: sess)
    courses = MagicMock(return_value=COURSES)
    monkeypatch.setattr(cd, "_courses", courses)

    cd.warm()

    courses.assert_called_once_with(sess)
    sess.mount.assert_called_once()
