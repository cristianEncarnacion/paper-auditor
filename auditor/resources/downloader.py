"""
Downloads the data and code a paper cites, so the review does not depend on the PDF alone.

What is downloaded: the files of a GitHub repository, a Zenodo record, a Figshare item or an OSF
project, the series matrix of a GEO accession, and direct links to data files.
Nothing else is requested: no article pages, no search, and never anybody else's assessment of
the paper (reviews, commentaries, corrections, retraction notices).

Every download is bounded in size and time, only file types the auditor can read are kept, and
archives are unpacked without following paths that leave the target folder. Downloaded code is
evidence to read; it is never executed.

@author Cristian Encarnacion
"""
from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import logging
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from auditor.ingest import CODE_EXTENSIONS, DOC_EXTENSIONS, TEXT_TABLE_EXTENSIONS
from auditor.ingest.data import DATA_EXTENSIONS, R_EXTENSIONS, RDS_EXTENSIONS, data_suffix
from auditor.resources.finder import (
    HOST_DIRECT,
    HOST_FIGSHARE,
    HOST_GEO,
    HOST_GITHUB,
    HOST_OSF,
    HOST_ZENODO,
    Resource,
)

logger = logging.getLogger(__name__)

USER_AGENT = "paper-auditor/1.0 (reads the data and code a paper cites)"
REQUEST_TIMEOUT = 20.0                  # seconds a server may stay silent
REQUEST_SECONDS = 45.0                  # one whole answer, however slowly it arrives
READ_CHUNK = 1 << 16
PAPER_SECONDS = 60.0                    # all downloads of one paper
MAX_FILE_BYTES = 10_000_000
MAX_RESOURCE_BYTES = 30_000_000
MAX_PAPER_BYTES = 60_000_000
# R data files are slow to read (about 5 s per MB): large ones would cost more time than they are worth.
SLOW_EXTENSIONS = frozenset(R_EXTENSIONS | RDS_EXTENSIONS)
MAX_SLOW_FILE_BYTES = 1_000_000
MAX_FILES_PER_RESOURCE = 200
MAX_LISTING_BYTES = 2_000_000           # a JSON answer of an archive's API
OSF_FOLDER_DEPTH = 2
ZIP_SUFFIX = ".zip"
KEPT_EXTENSIONS = frozenset((DATA_EXTENSIONS | CODE_EXTENSIONS | DOC_EXTENSIONS | TEXT_TABLE_EXTENSIONS) - {""})
KEPT_NAMES = frozenset({"readme", "description"})   # useful files that carry no extension
# Repository housekeeping: no evidence in it, and it would crowd the notes that describe the data.
NOISE_NAMES = frozenset({"license", "licence", "copying", "notice", "contributing", "code_of_conduct", "security",
                         "changelog", "authors", "citation"})
# A file that is somebody's assessment of the paper is never taken (competition rule 5b).
ASSESSMENT_NAME = re.compile(r"peer.?review|referee|errat(?:um|a)|corrigend|corrections?(?![a-z])|retraction|"
                             r"commentary|rebuttal", re.I)
BLOCKED_HOSTS = re.compile(r"^(?:localhost|.*\.local|.*\.internal|.*\.lan)$", re.I)
SLUG = re.compile(r"[^A-Za-z0-9._-]+")
SLUG_CHARS = 80
WINDOWS_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)
HTML_START = re.compile(rb"^\s*(?:<!doctype html|<html)", re.I)
HTML_EXTENSIONS = (".html", ".htm")
GEO_MATRIX = "https://ftp.ncbi.nlm.nih.gov/geo/series/{stub}nnn/{acc}/matrix/{acc}_series_matrix.txt.gz"
GITHUB_ARCHIVE = "https://github.com/{0}/{1}/archive/{2}.zip"
GITHUB_TREE = "https://api.github.com/repos/{0}/{1}/git/trees/{2}?recursive=1"
GITHUB_RAW = "https://raw.githubusercontent.com/{0}/{1}/{2}/{3}"
GITHUB_LATEST = "HEAD"      # the default branch, when the paper names no tag, branch or commit
DOWNLOAD_WORKERS = 8
ZENODO_RECORD = "https://zenodo.org/api/records/{0}"
ZENODO_FILE = "https://zenodo.org/records/{0}/files/{1}?download=1"
FIGSHARE_ITEM = "https://api.figshare.com/v2/articles/{0}"
OSF_FILES = "https://api.osf.io/v2/nodes/{0}/files/osfstorage/?format=json"


class DownloadRefused(Exception):
    """The download was not made or not kept, for a reason the dossier will print."""


@dataclass
class Budget:
    """Bytes and seconds left for the downloads of one paper."""
    bytes_left: int = MAX_PAPER_BYTES
    deadline: float = field(default_factory=lambda: time.monotonic() + PAPER_SECONDS)
    in_folder: frozenset[str] = frozenset()   # SHA-256 of the files the paper folder already holds

    def check(self) -> None:
        if time.monotonic() > self.deadline:
            raise DownloadRefused(f"the {PAPER_SECONDS:.0f} s allowed for downloads were used up")
        if self.bytes_left <= 0:
            raise DownloadRefused("the size allowed for downloads was used up")


@dataclass
class Fetched:
    """What one resource added to the output folder."""
    files: list[str] = field(default_factory=list)   # paths relative to the download folder of the resource
    bytes: int = 0
    skipped: int = 0                                 # files left out: type not read by the auditor, or too large
    failed: int = 0                                  # files that were asked for and did not arrive
    last_error: str = ""                             # why the last of those did not


def _public_http(url: str) -> None:
    """Refuses anything but a public web address: other schemes, local names, numeric addresses, and
    names that resolve to a private, loopback or link-local address."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    if parts.scheme not in ("http", "https") or not host or BLOCKED_HOSTS.match(host):
        raise DownloadRefused("not a public web address")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise DownloadRefused("numeric addresses are not downloaded")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return   # no local name service (a proxy resolves the name): the request itself will tell
    if any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise DownloadRefused("not a public web address")


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Every hop of a redirection must be a public web address too."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _public_http(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_CheckedRedirects)


def _too_large(limit: int) -> DownloadRefused:
    return DownloadRefused(f"larger than the {max(1, limit // 1_000_000)} MB limit")


def http_get(url: str, limit: int, timeout: float = REQUEST_TIMEOUT) -> bytes:
    """The body of a public URL, refused when it is larger than `limit` or takes longer than
    REQUEST_SECONDS to arrive. Tests replace this function."""
    _public_http(url)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    give_up = time.monotonic() + REQUEST_SECONDS
    chunks: list[bytes] = []
    received = 0
    with _OPENER.open(request, timeout=timeout) as response:
        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise _too_large(limit)
        while True:
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            received += len(chunk)
            if received > limit:
                raise _too_large(limit)
            if time.monotonic() > give_up:
                raise DownloadRefused(f"the answer took longer than {REQUEST_SECONDS:.0f} s")
            chunks.append(chunk)
    return b"".join(chunks)


def _kept(name: str) -> bool:
    path = Path(name)
    stem, suffix = path.stem.lower(), data_suffix(path)
    document = suffix in DOC_EXTENSIONS or suffix in TEXT_TABLE_EXTENSIONS
    if stem in NOISE_NAMES or document and ASSESSMENT_NAME.search(path.name):
        return False
    return suffix in KEPT_EXTENSIONS or stem in KEPT_NAMES and not path.suffix


def _size_limit(name: str) -> int:
    return MAX_SLOW_FILE_BYTES if data_suffix(Path(name)) in SLOW_EXTENSIONS else MAX_FILE_BYTES


def _safe_relative(name: str) -> PurePosixPath | None:
    """A path that stays inside the target folder on any system, or None: "../x", "/etc/x", "C:\\x",
    a drive letter or a Windows device name in any part ("a/C:x", "a/CON.csv") are refused."""
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or not path.parts:
        return None
    for part in path.parts:
        if part in ("..", ".") or ":" in part or WINDOWS_RESERVED.match(part) or part != part.rstrip(". "):
            return None
    return path


class Collector:
    """Writes the files of one resource under its folder, within the limits."""

    def __init__(self, folder: Path, budget: Budget) -> None:
        self.folder = folder
        self.budget = budget
        self.result = Fetched()
        self._left = MAX_RESOURCE_BYTES

    def capacity(self) -> int:
        """Bytes this resource may still add."""
        return min(self._left, self.budget.bytes_left)

    def room_for(self, size: int) -> bool:
        return (size <= MAX_FILE_BYTES and size <= self._left and size <= self.budget.bytes_left
                and len(self.result.files) < MAX_FILES_PER_RESOURCE)

    def missed(self, error: Exception) -> None:
        self.result.failed += 1
        self.result.last_error = _why(error)

    def save(self, name: str, body: bytes) -> None:
        relative = _safe_relative(name)
        duplicate = hashlib.sha256(body).hexdigest() in self.budget.in_folder   # the folder already has this file
        if (relative is None or duplicate or not _kept(relative.name) or len(body) > _size_limit(relative.name)
                or not self.room_for(len(body))):
            self.result.skipped += 1
            return
        target = self.folder.joinpath(*relative.parts)
        if not target.resolve().is_relative_to(self.folder.resolve()):   # a link below the folder leads elsewhere
            self.result.skipped += 1
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        self.result.files.append(relative.as_posix())
        self.result.bytes += len(body)
        self._left -= len(body)
        self.budget.bytes_left -= len(body)

    def save_archive(self, body: bytes, strip_top_folder: bool = False) -> None:
        """Unpacks a zip: regular files of kept types only, never outside the folder."""
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            for member in archive.infolist():
                name = member.filename
                if strip_top_folder:
                    name = name.split("/", 1)[1] if "/" in name else ""
                is_link = (member.external_attr >> 16) & 0o170000 == 0o120000
                if member.is_dir() or not name or is_link:
                    continue
                limit = min(_size_limit(name), self.capacity())
                if not _kept(name) or member.file_size > limit or not self.room_for(member.file_size):
                    self.result.skipped += 1
                    continue
                self.budget.check()
                with archive.open(member) as packed:    # the declared size can lie: read no more than the limit
                    body = packed.read(limit + 1)
                if len(body) > limit:
                    self.result.skipped += 1
                    continue
                self.save(name, body)

    def download(self, name: str, url: str, size: int | None = None) -> None:
        """One file of an archive listing; a zip is unpacked next to the other files."""
        self.budget.check()
        if not _kept(name) or (size is not None and (size > _size_limit(name) or not self.room_for(size))):
            self.result.skipped += 1
            return
        try:
            body = http_get(url, min(_size_limit(name), self._left, self.budget.bytes_left))
            if HTML_START.match(body) and not name.lower().endswith(HTML_EXTENSIONS):
                # the link leads to a web page (a landing or an article page), not to the file
                raise DownloadRefused("the link answers with a web page, not with the file")
        except Exception as exc:     # one file that does not arrive must not cost the other files of the resource
            logger.info("Could not download %s: %s", name, exc)
            self.missed(exc)
            return
        if name.lower().endswith(ZIP_SUFFIX):
            try:
                self.save_archive(body)
                return
            except zipfile.BadZipFile:
                logger.info("%s is not a readable zip; kept as a file", name)
        self.save(name, body)


def _json(url: str) -> Any:
    return json.loads(http_get(url, MAX_LISTING_BYTES).decode("utf-8", errors="replace"))


def _entries(answer: Any, key: str) -> list[dict[str, Any]]:
    """The list an archive's API gives under `key`. A record whose files are closed answers with
    something else, which is a reason to print, not an error."""
    listed = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(listed, list):
        raise DownloadRefused("the archive lists no public files for it")
    return [entry for entry in listed if isinstance(entry, dict)]


def _github_priority(entry: dict[str, Any]) -> tuple[int, int]:
    """Notes and code first, then data from the smallest file up: a large repository is sampled, not refused."""
    suffix = data_suffix(Path(str(entry["path"])))
    rank = 0 if suffix in DOC_EXTENSIONS or suffix in CODE_EXTENSIONS else 1
    return rank, int(entry.get("size") or 0)


def _github(resource: Resource, collector: Collector) -> None:
    """File by file from the repository's listing, so its size does not matter; if the listing is not
    available (GitHub limits anonymous requests), the whole archive is tried instead."""
    owner, repository = resource.key
    version = urllib.parse.quote(resource.ref or GITHUB_LATEST, safe="")   # the version the paper points to
    try:
        listing = _json(GITHUB_TREE.format(owner, repository, version))
        if not isinstance(listing, dict) or not isinstance(listing.get("tree"), list):
            raise DownloadRefused("the repository listing has no files")
        tree = [e for e in listing["tree"] if isinstance(e, dict)]
    except Exception as exc:
        logger.info("No file listing for %s (%s); trying the archive", resource.name, exc)
        body = http_get(GITHUB_ARCHIVE.format(owner, repository, version),
                        min(MAX_RESOURCE_BYTES, collector.budget.bytes_left))
        collector.save_archive(body, strip_top_folder=True)
        return
    blobs = [e for e in tree if e.get("type") == "blob" and e.get("path") and isinstance(e.get("size"), int)]
    chosen, planned = [], 0
    for entry in sorted((e for e in blobs if _kept(str(e["path"]))), key=_github_priority):
        size = int(entry.get("size") or 0)
        fits = size <= _size_limit(str(entry["path"])) and planned + size <= collector.capacity()
        if len(chosen) < MAX_FILES_PER_RESOURCE and fits:
            chosen.append(entry)
            planned += size
    collector.result.skipped += len(blobs) - len(chosen)

    def fetch(entry: dict[str, Any]) -> bytes | Exception:
        try:
            collector.budget.check()
            path = urllib.parse.quote(str(entry["path"]))
            return http_get(GITHUB_RAW.format(owner, repository, version, path), _size_limit(str(entry["path"])))
        except Exception as exc:
            logger.info("Could not download %s of %s: %s", entry["path"], resource.name, exc)
            return exc

    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        bodies = list(pool.map(fetch, chosen))
    for entry, body in zip(chosen, bodies, strict=True):
        if isinstance(body, Exception):
            collector.missed(body)
        else:
            collector.save(str(entry["path"]), body)


def _zenodo(resource: Resource, collector: Collector) -> None:
    record = resource.key[0]
    for entry in _entries(_json(ZENODO_RECORD.format(record)), "files"):
        name = str(entry.get("key") or entry.get("filename") or "")
        link = (entry.get("links") or {}).get("self") or ZENODO_FILE.format(record, urllib.parse.quote(name))
        if name:
            collector.download(name, link, entry.get("size"))


def _figshare(resource: Resource, collector: Collector) -> None:
    for entry in _entries(_json(FIGSHARE_ITEM.format(resource.key[0])), "files"):
        if entry.get("name") and entry.get("download_url"):
            collector.download(str(entry["name"]), str(entry["download_url"]), entry.get("size"))


def _osf(resource: Resource, collector: Collector) -> None:
    def walk(url: str, prefix: str, depth: int) -> None:
        for entry in _entries(_json(url), "data"):
            attributes, links = entry.get("attributes") or {}, entry.get("links") or {}
            name = prefix + str(attributes.get("name") or "")
            if attributes.get("kind") == "file" and links.get("download"):
                collector.download(name, str(links["download"]), attributes.get("size"))
            elif attributes.get("kind") == "folder" and depth < OSF_FOLDER_DEPTH:
                inside = (((entry.get("relationships") or {}).get("files") or {}).get("links") or {}).get("related")
                href = inside.get("href") if isinstance(inside, dict) else inside
                if href:
                    walk(str(href), name + "/", depth + 1)

    walk(OSF_FILES.format(resource.key[0].lower()), "", 0)


def _geo(resource: Resource, collector: Collector) -> None:
    accession = resource.key[0].upper()
    stub = accession[:-3] if len(accession) > 6 else "GSE"   # GSE12345 -> GSE12nnn, GSE123 -> GSEnnn
    collector.download(f"{accession}_series_matrix.txt.gz", GEO_MATRIX.format(stub=stub, acc=accession))


def _direct(resource: Resource, collector: Collector) -> None:
    name = PurePosixPath(urllib.parse.urlsplit(resource.url).path).name
    collector.download(name, resource.url)


DOWNLOADERS: dict[str, Callable[[Resource, Collector], None]] = {
    HOST_GITHUB: _github, HOST_ZENODO: _zenodo, HOST_FIGSHARE: _figshare, HOST_OSF: _osf, HOST_GEO: _geo,
    HOST_DIRECT: _direct,
}


def slug(name: str) -> str:
    """Folder name of a resource: "github.com/owner/repo" -> "github.com_owner_repo"."""
    clean = SLUG.sub("_", name).strip("_") or "resource"
    if len(clean) <= SLUG_CHARS:
        return clean
    return f"{clean[:SLUG_CHARS]}_{hashlib.sha256(name.encode()).hexdigest()[:8]}"   # long names stay distinct


def _why(error: Exception) -> str:
    if isinstance(error, DownloadRefused):
        return str(error)
    if isinstance(error, urllib.error.HTTPError):
        return f"the server answered {error.code}"
    if isinstance(error, (urllib.error.URLError, TimeoutError, OSError)):
        return f"no answer from the server ({error.__class__.__name__})"
    return f"{error.__class__.__name__}: {error}"


def obtain(resource: Resource, root: Path, budget: Budget) -> tuple[Fetched, str]:
    """Downloads one resource under `root/<slug>`. Returns what was kept and, when nothing was, why."""
    collector = Collector(root / slug(resource.name), budget)
    try:
        budget.check()
        DOWNLOADERS[resource.host or ""](resource, collector)
    except Exception as exc:   # a download must never stop the review
        logger.info("Could not download %s: %s", resource.name, exc)
        if not collector.result.files:
            return collector.result, _why(exc)
    if not collector.result.files:
        if collector.result.failed:
            return collector.result, (f"{collector.result.failed} file(s) were asked for and did not arrive "
                                      f"({collector.result.last_error})")
        return collector.result, "it holds no file of a type the auditor reads"
    return collector.result, ""
