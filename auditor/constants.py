"""
Names shared by more than one module (file names of the paper folder and of the outputs).
Module-specific tuning values stay in their own module.

@author Cristian Encarnacion
"""
from __future__ import annotations

# ---- input folder -------------------------------------------------------------------------
MAIN_PDF = "paper.pdf"
PDF_SUFFIX = ".pdf"
LABEL_TRANSCRIBED = "transcribed scan"   # label of text blocks read from a page image by the model
SECTION_JOIN = " / "   # section label of a text block that starts in one section and ends in the next

# ---- output folder (one sub-folder per paper) -----------------------------------------------
DOSSIER_JSON = "dossier.json"
DOSSIER_MD = "dossier.md"
DOSSIER_HTML = "dossier.html"
EVIDENCE_JSON = "evidence.json"
CLAIMS_JSON = "claims.json"
FINDINGS_JSON = "findings.json"
WORK_SUBDIR = "work"
# Resources the paper cites are downloaded here, next to the dossier; also the prefix of their evidence ids.
FETCHED_SUBDIR = "fetched"
COLLECTION_BASENAME = "collection_summary"
RUN_REPORT_JSON = "run_report.json"

# Pipeline stages, in order. The time spent in each is reported in every dossier.
STAGE_INGEST = "ingest"
STAGE_RESOURCES = "cited resources"
STAGE_TRANSCRIBE = "transcribe scans"
STAGE_CLAIMS = "claims"
STAGE_ANALYSIS = "checks, re-analysis and figures"
STAGE_VERDICTS = "verdicts"
STAGE_SYNTHESIS = "gaps, questions and recommendation"
PIPELINE_STAGES = (STAGE_INGEST, STAGE_TRANSCRIBE, STAGE_RESOURCES, STAGE_CLAIMS, STAGE_ANALYSIS, STAGE_VERDICTS,
                   STAGE_SYNTHESIS)

# A re-analysis script, the file that keeps what it printed, and the id fragment of that output
SCRIPT_SUFFIX = ".py"
SCRIPT_LOG_SUFFIX = ".log"
SCRIPT_OUTPUT = "OUT"
