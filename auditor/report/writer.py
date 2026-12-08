"""
Writes the per-paper dossier in its three formats: dossier.json, dossier.md and dossier.html.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from auditor.constants import DOSSIER_HTML, DOSSIER_JSON, DOSSIER_MD
from auditor.models import Dossier, EvidenceStore
from auditor.report.common import CitationIndex, truncate_summary
from auditor.report.html import COLLECTION_HREF, render_html
from auditor.report.markdown import render_markdown

logger = logging.getLogger(__name__)



def write_dossier(dossier: Dossier, store: EvidenceStore, paper_dir: Optional[Path], out_dir: Path,
                  collection_href: Optional[str] = COLLECTION_HREF) -> None:
    """Write dossier.json/.md/.html into `out_dir` (the paper's output folder).

    `paper_dir` is the original paper folder; links to `paper.pdf#page=N` and data files are made
    relative to `out_dir` so the viewer works when the outputs sit next to the papers.
    `collection_href` is the link back to the collection summary; None for a dossier that stands alone.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dossier = dossier.model_copy(update={"summary": truncate_summary(dossier.summary)})
    (out_dir / DOSSIER_JSON).write_text(dossier.model_dump_json(indent=2), encoding="utf-8")
    paper_path = Path(paper_dir) if paper_dir else None
    md = render_markdown(dossier, CitationIndex(store, paper_path, out_dir), out_dir)
    (out_dir / DOSSIER_MD).write_text(md, encoding="utf-8")
    html = render_html(dossier, CitationIndex(store, paper_path, out_dir), out_dir, collection_href=collection_href)
    (out_dir / DOSSIER_HTML).write_text(html, encoding="utf-8", newline="\n")
    logger.info("Dossier for %s written to %s", dossier.paper_id, out_dir)
