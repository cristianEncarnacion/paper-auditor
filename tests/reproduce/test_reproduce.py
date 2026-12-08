"""
Tests for module C (reproduction) with FakeLLM: execution, timeout, network block, tolerance,
one repair after an error, and no model call without data.

@author Cristian Encarnacion
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from auditor.llm import FakeLLM
from auditor.models import Claim, ClaimType, EvidenceStore, ReportedValue, Span, SpanKind, Verdict
from auditor.reproduce import reproduce
from auditor.reproduce.compare import compare, printed_decimals, severity, tolerance
from auditor.reproduce.runner import NO_DATA_REASON, parse_output
from auditor.reproduce.sandbox import run_script

CSV = "group,events,total\nhigh,40,200\nlow,10,200\n"
TEXT = "Incidence was 20.0% in the high-score group and 5.0% in the low-score group."
PLAN = {"reproducible": True, "reason": "counts available", "files": ["counts.csv"],
        "values": ["incidence high"], "approach": "events/total*100"}
GOOD = """import sys, json, pathlib
import pandas as pd
df = pd.read_csv(pathlib.Path(sys.argv[1]) / "counts.csv")
row = df[df.group == "high"].iloc[0]
print("debug line")
print(json.dumps({"recomputed": {"incidence high": float(row.events / row.total * 100)}, "exact": True, "notes": "ok"}))
"""


def _store(with_data: bool = True) -> EvidenceStore:
    spans = [Span(id="paper.pdf#p2:L1-L3", kind=SpanKind.TEXT, file="paper.pdf", page=2, section="Results", text=TEXT)]
    if with_data:
        spans.append(Span(id="counts.csv#ALL", kind=SpanKind.DATA_TABLE, file="counts.csv", label="ALL",
                          text="ALL: 2 rows x 3 columns\ncolumns: group | events | total\nfirst rows:\nhigh | 40 | 200"))
    return EvidenceStore(paper_id="t", paper_dir=".", spans=spans)


def _claim(value: float = 20.0) -> Claim:
    return Claim(claim_id="C1", text="Incidence was 20.0% in the high-score group", quote="20.0% in the high-score group",
                 type=ClaimType.QUANTITATIVE, importance=1, span_ids=["paper.pdf#p2:L1-L3"],
                 reported_values=[ReportedValue(name="incidence high", value=value, unit="%",
                                                span_id="paper.pdf#p2:L1-L3")])


@pytest.fixture()
def paper(tmp_path: Path) -> Path:
    d = tmp_path / "paper"
    d.mkdir()
    (d / "counts.csv").write_text(CSV, encoding="utf-8")
    return d


def _script(tmp_path: Path, code: str) -> Path:
    p = tmp_path / "s.py"
    p.write_text(code, encoding="utf-8")
    return p


# --------------------------------------------------------------------------- sandbox
def test_script_runs_and_reads_paper_folder(tmp_path, paper):
    r = run_script(_script(tmp_path, GOOD), paper)
    assert r.ok and parse_output(r.stdout)["recomputed"] == {"incidence high": 20.0}


def test_timeout_kills_script(tmp_path, paper):
    r = run_script(_script(tmp_path, "import time\ntime.sleep(30)\n"), paper, timeout=2)
    assert r.timed_out and not r.ok and r.seconds < 15


def test_network_is_blocked(tmp_path, paper):
    code = ("import socket, json\ntry:\n    socket.create_connection(('example.com', 80), timeout=2)\n    res = 'open'\n"
            "except OSError as e:\n    res = str(e)\nprint(json.dumps({'recomputed': {}, 'notes': res}))\n")
    r = run_script(_script(tmp_path, code), paper)
    assert r.ok and "network access is disabled" in parse_output(r.stdout)["notes"]


def test_child_processes_are_blocked(tmp_path, paper):
    r = run_script(_script(tmp_path, "import subprocess\nsubprocess.run(['cmd', '/c', 'echo hi'])\n"), paper)
    assert not r.ok and "disabled" in r.stderr


def test_secrets_are_not_inherited(tmp_path, paper, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-value")
    code = "import os, json\nprint(json.dumps({'recomputed': {}, 'notes': os.environ.get('ANTHROPIC_API_KEY', 'none')}))\n"
    assert parse_output(run_script(_script(tmp_path, code), paper).stdout)["notes"] == "none"


# --------------------------------------------------------------------------- comparison
def test_tolerance_follows_printed_decimals():
    assert printed_decimals(0.534, "c-statistic 0.534 (0.51–0.56)") == 3
    assert printed_decimals(0.5, "frequency 0.50 in cases") == 2
    assert tolerance(0.534, 3) == pytest.approx(0.0005 + 0.005 * 0.534)
    v = ReportedValue(name="c-statistic", value=0.534, span_id="x")
    assert compare(v, 0.5344, "0.534").within
    assert not compare(v, 0.560, "0.534").within


def test_percent_vs_fraction_is_reconciled():
    v = ReportedValue(name="incidence", value=20.0, unit="%", span_id="x")
    c = compare(v, 0.2, "20.0%")
    assert c.within and "fraction" in c.note


@pytest.mark.parametrize("name,unit,rep,new,expected", [
    ("p value", None, 0.01, 0.20, 1),          # significance lost
    ("odds ratio", "OR", 1.8, 0.9, 1),         # crosses 1
    ("mean difference", None, 2.0, -1.0, 1),   # sign flips
    ("odds ratio", "OR", 1.8, 2.4, 2),         # wrong number, same conclusion
    ("incidence", "%", 20.0, 20.2, 3),         # rounding slip
])
def test_severity(name, unit, rep, new, expected):
    v = ReportedValue(name=name, value=rep, unit=unit, span_id="x")
    assert severity(v, new, tolerance(rep, 1)) == expected


# --------------------------------------------------------------------------- end to end
def test_verified_end_to_end(tmp_path, paper):
    store, llm = _store(), FakeLLM([PLAN, {"code": GOOD}])
    attempts, findings = reproduce(store, [_claim()], paper, tmp_path / "out", llm)
    a, f = attempts[0], findings[0]
    assert a.ran and a.within_tolerance and a.recomputed == {"incidence high": 20.0}
    assert f.source == "repro" and f.status == Verdict.VERIFIED and f.artifact == "repro/claim_C1.py"
    script = (tmp_path / "out" / "repro" / "claim_C1.py").read_text(encoding="utf-8")
    assert script.startswith("# Re-analysis of claim C1") and "Generated" in script
    assert (tmp_path / "out" / "repro" / "claim_C1.log").exists()
    computed = store.get("repro/claim_C1.py#OUT")
    assert computed and computed.kind == SpanKind.COMPUTED and json.loads(computed.text)["recomputed"]
    for c in f.citations:                       # every quote is verbatim
        assert c.quote in store.get(c.span_id).text
    assert {c.span_id for c in f.citations} == {"paper.pdf#p2:L1-L3", "repro/claim_C1.py#OUT"}
    assert [c["tier"] for c in llm.calls] == ["plan", "code"]


def test_contradicted_with_severity(tmp_path, paper):
    attempts, findings = reproduce(_store(), [_claim(value=35.0)], paper, tmp_path / "out",
                                   FakeLLM([PLAN, {"code": GOOD}]))
    assert findings[0].status == Verdict.CONTRADICTED and findings[0].severity == 2
    assert "35" in findings[0].expected and "20" in findings[0].observed


def test_repair_after_error(tmp_path, paper):
    broken = GOOD.replace('"counts.csv"', '"missing.csv"')
    llm = FakeLLM([PLAN, {"code": broken}, {"code": GOOD}])
    attempts, findings = reproduce(_store(), [_claim()], paper, tmp_path / "out", llm)
    assert attempts[0].ran and findings[0].status == Verdict.VERIFIED
    assert len(llm.calls) == 3 and "FileNotFoundError" in llm.calls[2]["user"]
    assert "attempt 2" in (tmp_path / "out" / "repro" / "claim_C1.log").read_text(encoding="utf-8")


def test_repair_only_once(tmp_path, paper):
    broken = "import sys\nraise ValueError('boom ' + sys.argv[1][:0])\n"
    llm = FakeLLM([PLAN, {"code": broken}, {"code": broken}, {"code": GOOD}])
    attempts, findings = reproduce(_store(), [_claim()], paper, tmp_path / "out", llm)
    assert not attempts[0].ran and "boom" in attempts[0].error
    assert findings[0].status == Verdict.CANNOT_BE_ASSESSED and len(llm.calls) == 3


def test_not_reproducible_plan_writes_no_script(tmp_path, paper):
    llm = FakeLLM([{"reproducible": False, "reason": "only aggregate figures"}])
    attempts, findings = reproduce(_store(), [_claim()], paper, tmp_path / "out", llm)
    assert not attempts[0].ran and "only aggregate figures" in attempts[0].error and not findings
    assert not (tmp_path / "out" / "repro").exists() and len(llm.calls) == 1


def test_no_data_means_no_model_call(tmp_path, paper):
    llm = FakeLLM([PLAN, {"code": GOOD}])
    attempts, findings = reproduce(_store(with_data=False), [_claim()], paper, tmp_path / "out", llm)
    assert [(a.claim_id, a.ran, a.error) for a in attempts] == [("C1", False, NO_DATA_REASON)] and not findings
    assert llm.calls == []


def test_claims_without_numbers_are_skipped(tmp_path, paper):
    claim = _claim().model_copy(update={"reported_values": []})
    llm = FakeLLM([PLAN])
    assert reproduce(_store(), [claim], paper, tmp_path / "out", llm) == ([], []) and llm.calls == []


def test_any_claim_that_reports_a_number_is_a_candidate():
    from auditor.reproduce.runner import candidate_claims
    association = _claim().model_copy(update={"type": ClaimType.ASSOCIATION, "importance": 1})
    quantitative = _claim().model_copy(update={"importance": 1})
    assert candidate_claims([association, quantitative]) == [quantitative, association]


def test_scripts_that_unpickle_or_build_code_are_refused():
    from auditor.reproduce.runner import unsafe_reason
    assert unsafe_reason("import pickle\npickle.load(open(p, 'rb'))")
    assert unsafe_reason("np.load(p, allow_pickle=True)") and unsafe_reason("eval('1+1')")
    assert unsafe_reason("import pandas as pd\ndf = pd.read_csv(p)") is None


# --------------------------------------------------------------------------- review regressions
from auditor.reproduce import sandbox as sandbox_module  # noqa: E402
from auditor.reproduce.compare import match_key  # noqa: E402
from auditor.reproduce.runner import MAX_CLAIMS, file_ids, scrub  # noqa: E402


class KeyedLLM(FakeLLM):
    """Answers by claim id found in the prompt, so parallel claims never swap responses."""

    def __init__(self, by_claim: dict[str, list]):
        super().__init__()
        self.by_claim = {k: list(v) for k, v in by_claim.items()}

    def complete_json(self, system, user, tier="fast", images=None, max_tokens=4096, context=None):
        with self._lock:
            self.calls.append({"system": system, "user": user, "tier": tier})
            cid = next(k for k in self.by_claim if f"CLAIM {k}:" in user)
            return self.by_claim[cid].pop(0)


def test_names_are_never_fuzzily_paired():
    rec = {"incidence tertile 2": 1.0, "OR p value": 0.03}
    assert match_key("incidence tertile 1", rec) is None
    assert match_key("OR", rec) is None
    assert match_key("Incidence  Tertile-2", rec) == "incidence tertile 2"


@pytest.mark.parametrize("name,unit,p_text,rep,new,within,sev", [
    ("p value", None, "<0.05", 0.05, 0.01, True, 3),        # bound satisfied
    ("p value", None, "<0.001", 0.001, 2e-7, True, 3),
    ("p value", None, "<0.001", 0.001, 0.20, False, 1),     # no longer significant
    ("odds ratio", "OR", None, 0.80, 1.25, False, 2),       # reciprocal: convention, not refutation
    ("mean difference", None, None, 2.0, -2.0, False, 2),   # A−B vs B−A
    ("sex ratio of cases", None, None, 1.2, 0.8, False, 2), # not an effect ratio
    ("biological replicates", None, None, 50, 3, False, 2), # "log" inside a word is not an effect
    ("allele frequency p", None, None, 0.4, 0.04, False, 2),# bare "p" is not a p value
])
def test_severity_is_conservative(name, unit, p_text, rep, new, within, sev):
    v = ReportedValue(name=name, value=rep, unit=unit, p_value=p_text, span_id="x")
    c = compare(v, new, "")
    assert c.within is within and c.severity == sev


def test_percent_rescale_only_from_fraction():
    v = ReportedValue(name="incidence", value=0.5, unit="%", span_id="x")
    assert not compare(v, 50.0, "0.5%").within            # a real 100x error stays an error


def test_counts_are_exact():
    v = ReportedValue(name="cases", value=1000, unit="count", span_id="x")
    assert compare(v, 1000, "1000 cases").within and not compare(v, 1004, "1000 cases").within


def test_file_ids_are_unique():
    claims = [_claim().model_copy(update={"claim_id": i}) for i in ("C 1", "C/1", "c_1")]
    ids = list(file_ids(claims).values())
    assert len({i.lower() for i in ids}) == 3


def test_secrets_are_scrubbed():
    assert "sk-abc" not in scrub("key sk-abcdefghijkl1234 found") and "secret" not in scrub("API_KEY=secret").lower().split("=")[-1]


def test_original_data_is_not_modified(tmp_path, paper):
    code = ("import sys, pathlib, json\nfor f in pathlib.Path(sys.argv[1]).glob('*.csv'):\n    f.write_text('x')\n"
            "print(json.dumps({'recomputed': {}, 'notes': ''}))\n")
    assert run_script(_script(tmp_path, code), paper).ok
    assert (paper / "counts.csv").read_text(encoding="utf-8") == CSV


def test_timeout_kills_grandchildren(tmp_path, paper):
    marker = tmp_path / "alive.txt"
    code = (f"import multiprocessing, time, pathlib\n"
            f"def w():\n    time.sleep(6)\n    pathlib.Path(r'{marker}').write_text('alive')\n"
            f"if __name__ == '__main__':\n    p = multiprocessing.Process(target=w)\n    p.start()\n    time.sleep(60)\n")
    r = run_script(_script(tmp_path, code), paper, timeout=3)
    assert r.timed_out
    import time
    time.sleep(5)
    assert not marker.exists()


def test_output_flood_is_killed(tmp_path, paper, monkeypatch):
    monkeypatch.setattr(sandbox_module, "MAX_OUTPUT_BYTES", 2_000_000)
    r = run_script(_script(tmp_path, "while True:\n    print('x' * 100000)\n"), paper, timeout=30)
    assert not r.ok and "output limit" in r.stderr and len(r.stdout) <= sandbox_module.MAX_OUTPUT_CHARS


def test_no_repair_after_timeout(tmp_path, paper, monkeypatch):
    from auditor.reproduce import runner
    monkeypatch.setattr(runner, "run_script", lambda s, d, **extra: run_script(s, d, timeout=2, **extra))
    llm = FakeLLM([PLAN, {"code": "import sys, time\nfolder = sys.argv[1]\ntime.sleep(30)\n"}, {"code": GOOD}])
    attempts, findings = reproduce(_store(), [_claim()], paper, tmp_path / "out", llm)
    assert attempts[0].error == "timeout" and len(llm.calls) == 2


def test_script_that_ignores_data_is_rejected(tmp_path, paper):
    echo = 'import json\nprint(json.dumps({"recomputed": {"incidence high": 20.0}, "notes": ""}))\n'
    attempts, findings = reproduce(_store(), [_claim()], paper, tmp_path / "out", FakeLLM([PLAN, {"code": echo}]))
    assert not attempts[0].ran and not findings


def test_parallel_claims_keep_their_own_results(tmp_path, paper):
    claims = [_claim().model_copy(update={"claim_id": f"C{i}"}) for i in range(1, 5)]
    claims[1] = claims[1].model_copy(update={"reported_values": [
        claims[1].reported_values[0].model_copy(update={"value": 35.0})]})
    llm = KeyedLLM({c.claim_id: [PLAN, {"code": GOOD}] for c in claims})
    attempts, findings = reproduce(_store(), claims, paper, tmp_path / "out", llm)
    status = {f.claim_ids[0]: f.status for f in findings}
    assert status == {"C1": Verdict.VERIFIED, "C2": Verdict.CONTRADICTED, "C3": Verdict.VERIFIED, "C4": Verdict.VERIFIED}
    assert len({f.finding_id for f in findings}) == 4


def test_claims_over_cap_are_listed_without_model_calls(tmp_path, paper):
    claims = [_claim().model_copy(update={"claim_id": f"C{i}"}) for i in range(MAX_CLAIMS + 2)]
    llm = KeyedLLM({c.claim_id: [{"reproducible": False, "reason": "x"}] for c in claims})
    attempts, _ = reproduce(_store(), claims, paper, tmp_path / "out", llm)
    assert len(attempts) == MAX_CLAIMS + 2 and len(llm.calls) == MAX_CLAIMS
    assert sum("limit" in (a.error or "") for a in attempts) == 2


def test_duplicate_value_names_are_both_compared(tmp_path, paper):
    claim = _claim()
    v = claim.reported_values[0]
    claim = claim.model_copy(update={"reported_values": [v, v.model_copy(update={"value": 5.0})]})
    code = GOOD.replace('{"incidence high": float(row.events / row.total * 100)}',
                        '{"incidence high": 20.0, "incidence high (2)": 5.0}')
    attempts, findings = reproduce(_store(), [claim], paper, tmp_path / "out", FakeLLM([PLAN, {"code": code}]))
    assert findings[0].status == Verdict.VERIFIED and len(attempts[0].recomputed) == 2


def test_approximate_reanalysis_never_contradicts(tmp_path, paper):
    approx = GOOD.replace('"exact": True', '"exact": False')
    attempts, findings = reproduce(_store(), [_claim(value=35.0)], paper, tmp_path / "out", FakeLLM([PLAN, {"code": approx}]))
    assert findings[0].status == Verdict.CANNOT_BE_ASSESSED and findings[0].severity == 3
    assert "approximate" in findings[0].summary


def test_approximate_match_still_verifies(tmp_path, paper):
    approx = GOOD.replace('"exact": True', '"exact": False')
    _, findings = reproduce(_store(), [_claim()], paper, tmp_path / "out", FakeLLM([PLAN, {"code": approx}]))
    assert findings[0].status == Verdict.VERIFIED
