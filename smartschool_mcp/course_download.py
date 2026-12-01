"""``download_course``: from a course name to the file contents in one call.

The course is matched by name, abbreviation or id, its Documenten folders are
listed in parallel and every file is downloaded while the remaining folders
are still being listed. The files go back to the agent inside the tool result
(MCP embedded resources); nothing is written to the server's disk.
"""

from __future__ import annotations

import base64
import mimetypes
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from smartschool_mcp.server import ToolError, mcp, session
from smartschool_mcp.session import add_warmer, is_auth_url

if TYPE_CHECKING:
    from requests import Response
    from smartschool import Smartschool

WORKERS = max(1, int(os.environ.get("MCP_DOWNLOAD_WORKERS", "8")))
DEFAULT_MAX_MB = 40
HARD_MAX_MB = 60  # base64 + JSON copies of the payload must fit in 512 MB
MAX_FOLDERS = 300
LISTING_TTL_SECONDS = float(os.environ.get("MCP_LISTING_TTL_SECONDS", "300"))
_COURSES_ATTR = "_mcp_courses"
_POOL_ATTR = "_mcp_pool_mounted"
_ROWS_XPATH = (
    "//div[contains(concat(' ', normalize-space(@class), ' '), ' smsc_cm_body_row ')]"
)
_TEXT_TYPES = ("application/json", "application/xml", "text/csv")

_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
_login_lock = threading.Lock()
_folder_cls: type | None = None
_listings: dict[str, tuple[float, list[Any]]] = {}


def _executor() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="ss-dl")
    return _pool


def _norm(text: str) -> str:
    """Lowercase, accents dropped, every run of non-alphanumerics one space."""
    ascii_text = (
        unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    )
    return " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_text.lower()).split())


def _score(wanted: str, name: str) -> int:
    name = _norm(name)
    if not name:
        return 0
    words = name.split()
    compact_wanted = wanted.replace(" ", "")
    if name == wanted:
        return 100
    if compact_wanted == "".join(w[0] for w in words):
        return 90
    if name.startswith(wanted) or words[0] == compact_wanted:
        return 85
    if any(w.startswith(compact_wanted) for w in words):
        return 80
    if wanted in name:
        return 70
    if compact_wanted in name.replace(" ", ""):
        return 60
    ratio = SequenceMatcher(None, wanted, name).ratio()
    return int(ratio * 60) if ratio >= 0.75 else 0


def match_course(courses: list[Any], course: str) -> Any:
    """The course best matching *course*: id, name, abbreviation or close typo."""
    wanted = _norm(course)
    if not wanted:
        raise ToolError("Name the course, e.g. 'nrt' or 'wiskunde'.")
    if wanted.isdigit():
        for candidate in courses:
            if str(candidate.id) == wanted:
                return candidate
    scored = sorted(
        (
            (max(_score(wanted, c.name), _score(wanted, c.descr or "")), i, c)
            for i, c in enumerate(courses)
        ),
        key=lambda t: (-t[0], t[1]),
    )
    best = [c for s, _, c in scored if s and s == scored[0][0]] if scored else []
    if len(best) == 1:
        return best[0]
    options = best or [c for _, _, c in scored]
    names = ", ".join(f"{c.name} (id {c.id})" for c in options)
    raise ToolError(
        f"{'Several' if best else 'No'} courses match {course!r}. "
        f"Call again with one of: {names}"
    )


def _courses(sess: Smartschool) -> list[Any]:
    """The top-navigation courses, fetched once per session."""
    cached = getattr(sess, _COURSES_ATTR, None)
    if cached is None:
        from smartschool import TopNavCourses

        cached = list(TopNavCourses(sess))
        setattr(sess, _COURSES_ATTR, cached)
    return cached


def _prepare(sess: Smartschool) -> None:
    """Give the session one keep-alive connection per download worker."""
    if getattr(sess, _POOL_ATTR, False):
        return
    from requests.adapters import HTTPAdapter

    adapter = HTTPAdapter(pool_connections=2, pool_maxsize=max(10, WORKERS))
    sess.mount("https://", adapter)
    setattr(sess, _POOL_ATTR, True)


def _fetch(sess: Smartschool, url: str, **kwargs: Any) -> Response:
    """A plain GET on the live session, safe to run from many threads.

    ``Smartschool.request`` rewrites the cookie file after every request; the
    session was just probed live, so the fast path skips that and only falls
    back to the library's login handling (one thread at a time) when
    Smartschool answers with a login page.
    """
    import requests

    full = url if url.startswith("http") else sess.create_url(url)
    response = requests.Session.request(sess, "GET", full, stream=True, **kwargs)
    if is_auth_url(response.url) or response.status_code == 401:
        response.close()
        with _login_lock:
            response = sess.get(full, **kwargs)
    else:
        # One read of the whole body instead of requests' 10 KB chunk loop.
        response._content = response.raw.read(decode_content=True)
        setattr(response, "_content_consumed", True)  # noqa: B010
    response.raise_for_status()
    return response


def _folder_class() -> type:
    """``FolderItem`` that lists through ``_fetch`` and parses only the rows."""
    global _folder_cls
    if _folder_cls is not None:
        return _folder_cls
    import lxml.html
    from bs4 import BeautifulSoup
    from smartschool import FolderItem

    def rows_html(page: bytes) -> bytes:
        # The portal page is ~150 KB of navigation around a few rows: pick the
        # rows out with lxml (C) so BeautifulSoup only builds those.
        if b"smsc_cm_body_row" not in page:
            return b""
        tree = lxml.html.fromstring(page)
        return b"".join(lxml.html.tostring(row) for row in tree.xpath(_ROWS_XPATH))

    class FastFolder(FolderItem):  # type: ignore[misc]
        def _get_folder_html(self) -> Any:
            response = _fetch(
                self.session,
                self.browse_url or "",
                headers={
                    "Accept": "text/html",
                    "Referer": self.session.create_url("/"),
                },
            )
            return BeautifulSoup(rows_html(response.content), "lxml")

    _folder_cls = FastFolder
    return FastFolder


def _list_items(folder: Any) -> list[Any]:
    """The folder's entries, reused for ``LISTING_TTL_SECONDS``."""
    key = folder.browse_url or ""
    hit = _listings.get(key)
    now = time.monotonic()
    if hit is not None and now - hit[0] < LISTING_TTL_SECONDS:
        return hit[1]
    items = list(folder.items)
    _listings[key] = (now, items)
    return items


def warm() -> None:
    """Import the parsers and fetch the course list ahead of the first call."""
    try:
        _folder_class()
        sess = session()
        _prepare(sess)
        _courses(sess)
    except Exception:
        pass


def _mime_type(filename: str, response: Response) -> str:
    guessed = mimetypes.guess_type(filename)[0]
    if guessed:
        return guessed
    header = (response.headers.get("Content-Type") or "").split(";")[0].strip()
    return header or "application/octet-stream"


def _content_block(uri: str, mime: str, data: bytes) -> dict[str, Any]:
    if mime.startswith("image/"):
        return {
            "type": "image",
            "data": base64.b64encode(data).decode("ascii"),
            "mimeType": mime,
        }
    resource: dict[str, Any] = {"uri": uri, "mimeType": mime}
    if mime.startswith("text/") or mime in _TEXT_TYPES:
        try:
            resource["text"] = data.decode("utf-8")
        except UnicodeDecodeError:
            resource["blob"] = base64.b64encode(data).decode("ascii")
    else:
        resource["blob"] = base64.b64encode(data).decode("ascii")
    return {"type": "resource", "resource": resource}


def _wanted(query: list[str], path: str) -> bool:
    haystack = _norm(path)
    return all(word in haystack for word in query)


def download(course: str, document: str | None = None, max_mb: int = DEFAULT_MAX_MB):
    started = time.perf_counter()
    budget = min(max(int(max_mb or DEFAULT_MAX_MB), 1), HARD_MAX_MB) * 1024 * 1024
    query = _norm(document or "").split()

    sess = session()
    _prepare(sess)
    found = match_course(_courses(sess), course)

    from smartschool import FolderItem, InternetShortcut

    folder_cls = _folder_class()
    pool = _executor()
    root = folder_cls(session=sess, parent=None, course=found, name="(Root)")

    pending: dict[Future[Any], tuple[str, str, Any]] = {
        pool.submit(_list_items, root): ("folder", "", root)
    }
    folders = 1
    planned = 0
    files: list[dict[str, Any]] = []
    blocks: list[tuple[str, dict[str, Any]]] = []
    links: list[dict[str, str]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[str] = []
    received = 0

    def fetch_file(item: Any) -> tuple[bytes, str]:
        response = _fetch(sess, item.download_url)
        return response.content, _mime_type(item.filename, response)

    while pending:
        done, _ = wait(pending, return_when=FIRST_COMPLETED)
        for future in done:
            kind, path, item = pending.pop(future)
            try:
                result = future.result()
            except Exception as exc:
                errors.append(
                    f"{path + item.name if kind == 'file' else path or '/'}: {exc}"
                )
                continue
            if kind == "folder":
                for child in result:
                    if isinstance(child, FolderItem):
                        if folders >= MAX_FOLDERS:
                            errors.append(f"Stopped after {MAX_FOLDERS} folders")
                            continue
                        folders += 1
                        sub = folder_cls(
                            session=sess,
                            parent=item,
                            course=found,
                            name=child.name,
                            browse_url=child.browse_url,
                        )
                        sub_path = f"{path}{child.name}/"
                        pending[pool.submit(_list_items, sub)] = (
                            "folder",
                            sub_path,
                            sub,
                        )
                    elif not _wanted(query, f"{path}{child.name}"):
                        continue
                    elif isinstance(child, InternetShortcut):
                        links.append(
                            {"path": path, "name": child.name, "url": child.link}
                        )
                    elif not child.download_url:
                        skipped.append(
                            {
                                "path": path,
                                "name": child.name,
                                "reason": "no download link",
                            }
                        )
                    else:
                        size = int((child.size_kb or 0) * 1024)
                        if planned + size > budget:
                            skipped.append(
                                {
                                    "path": path,
                                    "name": child.name,
                                    "reason": f"over max_mb ({budget >> 20} MB)",
                                }
                            )
                            continue
                        planned += size
                        pending[pool.submit(fetch_file, child)] = ("file", path, child)
                continue
            data, mime = result
            if received + len(data) > budget:
                skipped.append(
                    {
                        "path": path,
                        "name": item.filename,
                        "reason": f"over max_mb ({budget >> 20} MB)",
                    }
                )
                continue
            received += len(data)
            uri = f"smartschool://courses/{found.id}/documents/{item.id}/{quote(item.filename)}"
            files.append(
                {
                    "path": path,
                    "name": item.filename,
                    "mimeType": mime,
                    "bytes": len(data),
                    "uri": uri,
                }
            )
            blocks.append((f"{path}{item.filename}", _content_block(uri, mime, data)))

    if query and not files and not links:
        raise ToolError(f"No document in {found.name} matches {document!r}.")
    files.sort(key=lambda f: (f["path"], f["name"]))
    blocks.sort(key=lambda b: b[0])
    summary: dict[str, Any] = {
        "course": {"id": found.id, "name": found.name, "teacher": found.teacher},
        "files": files,
        "total_bytes": received,
        "folders": folders,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    if links:
        summary["links"] = links
    if skipped:
        summary["skipped"] = skipped
    if errors:
        summary["errors"] = errors
    from smartschool_mcp.core import dumps

    return {
        "content": [{"type": "text", "text": dumps(summary).decode()}]
        + [block for _, block in blocks],
        "structuredContent": summary,
        "isError": False,
    }


mcp.add_tool(
    download,
    name="download_course",
    description=(
        "Download the documents of a Smartschool course (vak) straight into this "
        "conversation, e.g. 'download de volledige cursus van nrt'. Finds the "
        "course by name, abbreviation or id, walks all its Documenten folders and "
        "returns every file as an embedded resource (images as images, text as "
        "text, other files base64), after a JSON summary of paths, sizes and web "
        "links. Nothing is stored on the server. Use `document` to fetch only "
        "files whose folder or name contains those words."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "course": {
                "type": "string",
                "description": (
                    "Course name, part of it, abbreviation (e.g. 'nrt') or id."
                ),
            },
            "document": {
                "type": ["string", "null"],
                "description": (
                    "Only files whose folder path or name contains these words. "
                    "Leave out for the whole course."
                ),
            },
            "max_mb": {
                "type": "integer",
                "default": DEFAULT_MAX_MB,
                "description": (
                    f"Stop adding files after this many MB (max {HARD_MAX_MB})."
                ),
            },
        },
        "required": ["course"],
        "additionalProperties": False,
    },
    annotations={
        "title": "Download course",
        "readOnlyHint": True,
        "openWorldHint": True,
    },
)

add_warmer(warm)
