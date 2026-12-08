"""
Claim verification: evidence retrieval, verdicts and the citation guard.

@author Cristian Encarnacion
"""
from auditor.verify.assess import assess_claims, synthesize_dossier, warm_cache
from auditor.verify.citations import check_citation, guard, normalize

__all__ = ["guard", "check_citation", "normalize", "assess_claims", "synthesize_dossier", "warm_cache"]
