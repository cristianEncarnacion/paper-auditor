"""
Module C: re-analysis of the paper's data with generated scripts that are actually executed.

    reproduce(store, claims, paper_dir, out_dir, llm) -> (list[ReproAttempt], list[Finding])

@author Cristian Encarnacion
"""
from auditor.reproduce.runner import reproduce

__all__ = ["reproduce"]
