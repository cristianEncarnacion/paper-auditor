"""
Command line entry point.

    python -m auditor run <paper_folder_or_root> [--out outputs] [--workers 4] [--no-cache]
                                                  [--only-ingest] [--no-fetch] [--log-level INFO]

`<path>` can be a single paper folder (it contains a PDF) or a folder that holds several paper
folders. Papers run in parallel; a paper that fails still gets a minimal dossier and never stops
the others. Writes `<out>/run_report.json` with total and per-paper time, tokens and cost.

@author Cristian Encarnacion
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from auditor import pipeline
from auditor.constants import EVIDENCE_JSON, MAIN_PDF, PDF_SUFFIX, RUN_REPORT_JSON, WORK_SUBDIR
from auditor.ingest import build_evidence
from auditor.llm import ENV_API_KEY, LLM, LLMProtocol
from auditor.models import CollectionSummary, Dossier, EvidenceStore
from auditor.report import write_collection, write_dossier
from auditor.resources import ENV_FETCH, gather

logger = logging.getLogger("auditor")

DEFAULT_OUT = "outputs"
DEFAULT_WORKERS = 4
DEFAULT_LOG_LEVEL = "INFO"
MAX_SEARCH_DEPTH = 3   # how far below the given path a paper folder may be
ID_PATH_JOIN = "__"     # joins the folders of a paper id when two papers share a folder name
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
EXIT_OK = 0
EXIT_NO_PAPERS = 1
EXIT_NO_KEY = 2
EXIT_NOTHING_REVIEWED = 3
STATUS_OK = "ok"
STATUS_FAILED = "failed"
NO_CLAIMS_ERROR = "no claims could be extracted; the dossier holds only the automated checks"
MISSING_KEY_MESSAGE = (f"Missing API key. Set the environment variable {ENV_API_KEY} "
                       f"(or put {ENV_API_KEY}=... in a local .env file; see .env.example).")


def _pdfs(folder: Path) -> list[Path]:
    """PDF files directly inside `folder` (extension compared without case: PAPER.PDF counts)."""
    return [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == PDF_SUFFIX]


def _has_main_pdf(folder: Path) -> bool:
    return any(p.name.lower() == MAIN_PDF for p in _pdfs(folder))


def _has_paper_below(folder: Path, depth: int) -> bool:
    """True when a folder under `folder` holds a `paper.pdf` (so `folder` is a collection, not a paper)."""
    if depth == 0:
        return False
    return any(_has_main_pdf(child) or _has_paper_below(child, depth - 1) for child in _subfolders(folder))


def _subfolders(folder: Path) -> list[Path]:
    return sorted((p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")), key=lambda p: p.name)


def _paper_folders(root: Path, depth: int) -> list[Path]:
    """Paper folders at or below `root`; a paper folder is not searched further."""
    if _has_main_pdf(root) or (_pdfs(root) and not _has_paper_below(root, depth)):
        return [root]
    if depth == 0:
        return []
    return [found for child in _subfolders(root) for found in _paper_folders(child, depth - 1)]


def find_papers(root: Path) -> list[Path]:
    """Paper folders at or below `root`.

    A folder with `paper.pdf` is a paper. So is a folder that holds any other PDF, unless a folder
    below it has a `paper.pdf`: then it is a collection and its own PDF is a stray file (instructions,
    an overview). The rule is applied folder by folder, so a collection may mix both kinds and none
    is left out. Folders are searched a few levels down, so a single paper folder, a folder of
    papers, and an unzipped bundle with one extra level all work."""
    return _paper_folders(root, MAX_SEARCH_DEPTH) if root.is_dir() else []


def paper_ids(papers: list[Path], root: Path) -> dict[Path, str]:
    """Output folder name of each paper: its folder name, or its path below `root` when two papers
    share a folder name (`lot_a/paper_01` and `lot_b/paper_01` must not overwrite each other)."""
    # compared without case: on Windows and macOS "Study" and "study" are one output folder
    names = [p.name.casefold() for p in papers]
    shared = [p for p in papers if names.count(p.name.casefold()) > 1 and p != root]
    ids = {p: p.name for p in papers if p not in shared}
    taken = {name.casefold() for name in ids.values()}
    for paper in shared:
        base = ID_PATH_JOIN.join(paper.relative_to(root).parts)
        candidate, copy = base, 2
        while candidate.casefold() in taken:   # a folder may already be called "lot_a__paper_01"
            candidate, copy = f"{base}{ID_PATH_JOIN}{copy}", copy + 1
        ids[paper] = candidate
        taken.add(candidate.casefold())
    return {p: ids[p] for p in papers}


def _log_skipped(papers: list[Path], root: Path) -> None:
    """Folders next to the papers that hold no PDF are named in the log: nothing is dropped silently."""
    parents = {p.parent for p in papers if p != root}
    for parent in sorted(parents):
        for sibling in _subfolders(parent):
            if not _paper_folders(sibling, MAX_SEARCH_DEPTH):
                logger.warning("Folder %s has no PDF and was not reviewed", sibling)


def build_llm(no_cache: bool) -> LLMProtocol:
    return LLM(cache=not no_cache)


def _review_one(paper_dir: Path, out_dir: Path, llm: LLMProtocol,
                paper_id: str) -> tuple[Dossier, dict[str, Any]]:
    start = time.perf_counter()
    status, error = STATUS_OK, None
    try:
        dossier = pipeline.review_paper(paper_dir, out_dir, llm, paper_id=paper_id)
    except Exception as exc:  # one paper must never stop the others
        logger.exception("Review of %s failed", paper_id)
        status, error = STATUS_FAILED, f"{exc.__class__.__name__}: {exc}"
        dossier = pipeline.failed_dossier(paper_dir, exc, paper_id=paper_id)
        try:
            write_dossier(dossier, EvidenceStore(paper_id=paper_id), paper_dir, out_dir / paper_id)
        except Exception:
            logger.exception("Could not write the fallback dossier for %s", paper_id)
    if status == STATUS_OK and not dossier.claims:
        status, error = STATUS_FAILED, NO_CLAIMS_ERROR
    seconds = round(time.perf_counter() - start, 2)
    entry = {"paper_id": paper_id, "status": status, "error": error, "seconds": seconds,
             "input_tokens": dossier.stats.input_tokens, "output_tokens": dossier.stats.output_tokens,
             "cost_usd": dossier.stats.cost_usd, "claims": len(dossier.claims),
             "recommendation": dossier.recommendation.value}
    logger.info("%s: %s in %.1f s", paper_id, status, seconds)
    return dossier, entry


def _only_ingest(ids: dict[Path, str], out_dir: Path) -> int:
    for paper_dir, paper_id in ids.items():
        paper_out = out_dir / paper_id
        try:
            store = build_evidence(paper_dir, paper_out / WORK_SUBDIR)
            store.paper_id = paper_id
            paper_out.mkdir(parents=True, exist_ok=True)
            for resource in gather(store, paper_dir, paper_out):
                logger.info("%s cites %s: %s (%s)", paper_id, resource.name,
                            "obtained" if resource.obtained else "not obtained", resource.detail)
            (paper_out / EVIDENCE_JSON).write_text(store.model_dump_json(indent=2), encoding="utf-8")
            logger.info("%s: %d spans", paper_id, len(store.spans))
        except Exception:
            logger.exception("Ingest of %s failed", paper_id)
    return EXIT_OK


def run(path: Path, out_dir: Path, workers: int, no_cache: bool) -> int:
    papers = find_papers(path)
    if not papers:
        logger.error("No paper folders (with a PDF) found under %s", path)
        return EXIT_NO_PAPERS
    try:
        llm = build_llm(no_cache)
    except RuntimeError as exc:
        if ENV_API_KEY in str(exc):
            sys.stderr.write(MISSING_KEY_MESSAGE + "\n")
            return EXIT_NO_KEY
        raise
    out_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    start = time.perf_counter()
    ids = paper_ids(papers, path)
    _log_skipped(papers, path)
    logger.info("Reviewing %d paper(s) with %d worker(s)", len(papers), workers)

    results: dict[Path, tuple[Dossier, dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(_review_one, p, out_dir, llm, ids[p]): p for p in papers}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    dossiers = [results[p][0] for p in papers]
    entries = [results[p][1] for p in papers]

    summary = CollectionSummary(paper_ids=[d.paper_id for d in dossiers])
    if any(e["status"] == STATUS_OK for e in entries):  # do not pay for an empty summary
        try:
            summary = pipeline.summarize_collection(dossiers, llm, out_dir)
        except Exception:
            logger.exception("Collection summary failed")
    else:
        logger.warning("No paper was reviewed successfully: collection summary skipped")
    try:
        write_collection(summary, dossiers, out_dir, wall_seconds=time.perf_counter() - start)
    except Exception:
        logger.exception("Could not write the collection summary")

    stats = llm.stats
    report = {"started_at": started, "input_path": str(path), "workers": workers,
              "papers_total": len(papers), "papers_ok": sum(e["status"] == STATUS_OK for e in entries),
              "papers_failed": sum(e["status"] == STATUS_FAILED for e in entries),
              "total_seconds": round(time.perf_counter() - start, 2),
              "input_tokens": stats.input_tokens, "output_tokens": stats.output_tokens,
              "cost_usd": round(stats.cost_usd, 5), "models": stats.models, "papers": entries}
    (out_dir / RUN_REPORT_JSON).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Done: %d ok, %d failed, %.1f s, $%.4f -> %s", report["papers_ok"], report["papers_failed"],
                report["total_seconds"], report["cost_usd"], out_dir)
    if report["papers_ok"] == 0:   # nothing was reviewed: say why and let scripts see the failure
        logger.error("No paper could be reviewed. First error: %s", entries[0]["error"])
        return EXIT_NOTHING_REVIEWED
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m auditor",
                                     description="Evidence-traced review of scientific papers.")
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="Review one paper folder or a folder of papers.")
    run_p.add_argument("path", type=Path, help="Paper folder (with paper.pdf) or a folder of paper folders.")
    run_p.add_argument("--out", type=Path, default=Path(DEFAULT_OUT), help="Output folder.")
    run_p.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Papers processed in parallel.")
    run_p.add_argument("--no-cache", action="store_true", help="Disable the LLM response cache.")
    run_p.add_argument("--only-ingest", action="store_true", help="Only build evidence.json (no LLM, no key).")
    run_p.add_argument("--no-fetch", action="store_true",
                       help="Do not download the data and code the paper cites; only list them.")
    run_p.add_argument("--log-level", default=DEFAULT_LOG_LEVEL, help="DEBUG, INFO, WARNING...")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO), format=LOG_FORMAT)
    if not args.path.is_dir():
        sys.stderr.write(f"Not a folder: {args.path}\n")
        return EXIT_NO_PAPERS
    if args.no_fetch:
        os.environ[ENV_FETCH] = "0"
    if args.only_ingest:
        papers = find_papers(args.path)
        if not papers:
            sys.stderr.write(f"No paper folders (with a PDF) found under {args.path}\n")
            return EXIT_NO_PAPERS
        return _only_ingest(paper_ids(papers, args.path), args.out)
    return run(args.path, args.out, args.workers, args.no_cache)
