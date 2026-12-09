"""
make eval-model: the comparison with the last run, without a model.

The run itself needs a provider and is not part of CI; what it reports is
pinned here, because a comparison that silently skipped a set or called a
regression an improvement would make the whole command misleading.
"""
from __future__ import annotations

import json

from tests.llm_eval import model_eval


def _run(when, models="chat=groq:a fast=groq:b", fallbacks=0, **sets):
    return {
        "models": models, "when": when, "commit": "abc1234", "fallbacks": fallbacks,
        "sets": {
            name: {"cases": cases, "totals": model_eval.totals(cases), "hallucinations": []}
            for name, cases in sets.items()
        },
    }


def test_changes_are_split_into_worse_and_better():
    before = _run("1", en={"E1": "ok", "E2": "refused", "E3": "ok"})
    after = _run("2", en={"E1": "refused", "E2": "ok", "E3": "ok"})
    changes = {c.case_id: c.worse for c in model_eval.compare(before, after)}
    assert changes == {"E1": True, "E2": False}


def test_a_set_missing_from_the_last_run_is_not_compared():
    before = _run("1", en={"E1": "ok"})
    after = _run("2", en={"E1": "ok"}, fresh={"F1": "ok"})
    assert model_eval.compare(before, after) == []


def test_the_summary_says_when_calls_fell_back_to_rules():
    text = model_eval.summary(None, _run("2", fallbacks=7, en={"E1": "ok"}))
    assert "7 model call(s) fell back to rules" in text
    assert "No earlier run" in text


def test_the_summary_lists_regressions_first():
    before = _run("1", en={"E1": "ok", "E2": "refused"})
    after = _run("2", en={"E1": "HALLUCINATION", "E2": "ok"})
    text = model_eval.summary(before, after)
    assert text.index("WORSE: en E1: ok → HALLUCINATION") < text.index("better: en E2")
    assert "| en | 1 | 0 | 0 | 1 | 1 → 1 (+0) |" in text


def test_the_last_run_is_the_newest_with_the_same_models(tmp_path):
    runs = {
        "2026-12-01T100000Z.json": json.dumps(_run("old", en={})),
        "2026-12-02T100000Z.json": json.dumps(
            _run("other", models="chat=gemini:x fast=gemini:y", en={})
        ),
        "2026-12-03T100000Z.json": "not json",
    }
    for name, text in runs.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    found = model_eval.last_run(tmp_path, models="chat=groq:a fast=groq:b")
    assert found["when"] == "old"
    assert model_eval.last_run(tmp_path / "missing", models="x") is None


def test_an_incomplete_run_is_never_the_run_compared_with(tmp_path):
    full = _run("2026-12-01T00:00:00+00:00", en={"E1": "ok"})
    partial = _run("2026-12-02T00:00:00+00:00", en={"E1": "refused"})
    partial["incomplete"] = "en after 0 of 32 cases"
    (tmp_path / "1.json").write_text(json.dumps(full))
    (tmp_path / "2.json").write_text(json.dumps(partial))
    found = model_eval.last_run(tmp_path, models="chat=groq:a fast=groq:b")
    assert found["when"] == full["when"]


def test_the_summary_says_when_a_spent_quota_stopped_the_run():
    run = _run("2", en={"E1": "ok"})
    run["incomplete"] = "ne_romanized after 7 of 32 cases"
    run["quota_spent"] = ["groq:openai/gpt-oss-20b"]
    text = model_eval.summary(None, run)
    assert "INCOMPLETE: stopped at ne_romanized after 7 of 32 cases" in text
    assert "groq:openai/gpt-oss-20b" in text


def test_only_a_long_wait_stops_the_run():
    assert model_eval.long_spent({"a": 300.0, "b": 4.0}) == ["a"]
    assert model_eval.long_spent({"b": 4.0}) == []
