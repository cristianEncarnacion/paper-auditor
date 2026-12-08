"""
Module E: visual reading of figures with the multimodal model.

    check_figures(store, claims, paper_dir, out_dir, llm) -> list[Finding]

@author Cristian Encarnacion
"""
from auditor.figures.locate import MAX_FIGURE_CHECKS
from auditor.figures.vision import check_figures

__all__ = ["check_figures", "MAX_FIGURE_CHECKS"]
