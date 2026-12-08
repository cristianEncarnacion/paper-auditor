"""
Module D: review dossier (JSON, Markdown, self-contained HTML viewer) and collection summary.

    write_dossier(dossier, store, paper_dir, out_dir)
    write_collection(summary, dossiers, out_dir)

@author Cristian Encarnacion
"""
from auditor.report.collection import write_collection
from auditor.report.writer import write_dossier

__all__ = ["write_dossier", "write_collection"]
