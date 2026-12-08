"""
Cited resources: the datasets, code repositories and data files that the paper itself names.

    gather(store, paper_dir, paper_out) -> list[CitedResource]

The paper and its folder notes are searched for what they cite (`finder.identify`); what can be downloaded
is downloaded next to the dossier (`downloader.obtain`) and added to the evidence, so the checks, the
re-analysis and the verdicts can use it and cite it. Everything cited is listed in the dossier,
obtained or not, with the reason when it was not.

Set AUDITOR_FETCH=0 (or pass --no-fetch) to list the resources without downloading anything.

@author Cristian Encarnacion
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
from pathlib import Path

from auditor.constants import FETCHED_SUBDIR, WORK_SUBDIR
from auditor.ingest import add_folder
from auditor.models import CitedResource, EvidenceStore
from auditor.resources.downloader import MAX_FILE_BYTES, Budget, obtain, slug
from auditor.resources.finder import MAX_RESOURCES, REASON_TOO_MANY, Resource, identify

logger = logging.getLogger(__name__)

ENV_FETCH = "AUDITOR_FETCH"
OFF_VALUES = frozenset({"0", "false", "no", "off"})
REASON_OFF = "downloading is switched off for this run"
DETAIL_OBTAINED = "{files} file(s), {size} downloaded to {folder}/"
DETAIL_SKIPPED = ("; {skipped} other file(s) left out (already in the folder, a type the auditor does not read, "
                  "or over the size limit)")
DETAIL_FAILED = "; {failed} file(s) were asked for and did not arrive ({why})"

__all__ = ["ENV_FETCH", "enabled", "gather"]


def enabled() -> bool:
    return os.getenv(ENV_FETCH, "1").strip().lower() not in OFF_VALUES


def _size(count: int) -> str:
    return f"{count / 1_000_000:.1f} MB" if count >= 100_000 else f"{max(1, count // 1000)} kB"


def _listed(resource: Resource, reason: str) -> CitedResource:
    return CitedResource(name=resource.name, kind=resource.kind, url=resource.url, citation=resource.citation,
                         obtained=False, detail=reason)


def _folder_hashes(paper_dir: Path) -> frozenset[str]:
    """Fingerprints of the files already in the paper folder: a cited repository often holds the same
    supplementary workbook, and the same rows must not become evidence twice."""
    hashes: set[str] = set()
    if not paper_dir.is_dir():
        return frozenset()
    for path in paper_dir.rglob("*"):
        try:
            if path.is_symlink() or not path.is_file() or path.name.startswith("."):
                continue
            if path.stat().st_size <= MAX_FILE_BYTES:
                hashes.add(hashlib.sha256(path.read_bytes()).hexdigest())
        except OSError:      # a file that cannot be read is no duplicate of anything
            continue
    return frozenset(hashes)


def gather(store: EvidenceStore, paper_dir: Path, paper_out: Path) -> list[CitedResource]:
    """Lists what the paper cites, downloads what can be downloaded and adds it to `store`."""
    root = Path(paper_out) / FETCHED_SUBDIR
    if root.exists():     # what an earlier run downloaded here is not evidence of this run
        shutil.rmtree(root, ignore_errors=True)
    resources = identify(store)
    wanted = [r for r in resources if r.host is not None]
    budget: Budget | None = None
    listed: list[CitedResource] = []
    for resource in resources:
        if resource.host is None:
            listed.append(_listed(resource, resource.reason))
            continue
        if not enabled():
            listed.append(_listed(resource, REASON_OFF))
            continue
        if wanted.index(resource) >= MAX_RESOURCES:
            listed.append(_listed(resource, REASON_TOO_MANY))
            continue
        if budget is None:    # the folder is fingerprinted only when something is going to be downloaded
            budget = Budget(in_folder=_folder_hashes(Path(paper_dir)))
        fetched, reason = obtain(resource, root, budget)
        if reason:
            listed.append(_listed(resource, reason))
            continue
        folder = f"{FETCHED_SUBDIR}/{slug(resource.name)}"
        detail = DETAIL_OBTAINED.format(files=len(fetched.files), size=_size(fetched.bytes), folder=folder)
        if fetched.skipped:
            detail += DETAIL_SKIPPED.format(skipped=fetched.skipped)
        if fetched.failed:
            detail += DETAIL_FAILED.format(failed=fetched.failed, why=fetched.last_error)
        listed.append(CitedResource(name=resource.name, kind=resource.kind, url=resource.url,
                                    citation=resource.citation, obtained=True, detail=detail,
                                    files=[f"{folder}/{name}" for name in fetched.files], bytes=fetched.bytes))
    if any(r.obtained for r in listed):
        added = add_folder(store, root, f"{FETCHED_SUBDIR}/", Path(paper_dir), Path(paper_out) / WORK_SUBDIR)
        logger.info("Cited resources of %s: %d obtained, %d evidence blocks added", store.paper_id,
                    sum(r.obtained for r in listed), added)
    return listed
