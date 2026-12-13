"""
The model path, measured on demand and compared with the last run.

CI runs every evaluation keyless: deterministic, free, and what a hotel
degrades to when its quota runs out. But with a key configured, guests are
answered by the model, and nothing in CI watches that. This does:

    make eval-model                      # all four sets
    make eval-model ARGS="--sets en"     # one set: en, ne_romanized,
                                         # ne_devanagari, fresh

It runs the same 128 cases as the CI gates (R5 in three languages plus the
fresh Devanagari set) with whatever provider .env configures, judges them
with the same literal judge, then:

  - saves the run to backend/eval-runs/model/<time>.json (gitignored: the
    replies are model output about a fictional hotel, but they are still
    not something to commit on every run)
  - compares it, case by case, with the last saved run that used the same
    models, and prints what got better and what got worse
  - counts model calls that FELL BACK to rules during the run, and names
    the cases and turns they hit. A rate-limited run partly measured the
    keyless path, and says which verdicts that touches instead of passing
    them off as the model's result.
  - STOPS when a model's quota is spent (Groq's daily limit). Before, the
    run carried on with every call falling back, and saved a keyless
    measurement under the model's name. A stopped run is saved, marked
    incomplete, and never used as the run to compare with.

Exit status: 1 on any hallucination, 3 if a spent quota stopped the run,
0 otherwise. A case getting worse is
printed, not fatal: a hosted model's answers vary run to run, so judge the
trend over a few runs before acting on one.

Everything happens in one transaction that is rolled back, against a copy
of the demo hotel under its own name: the demo you show is never touched,
and nothing is written to the database.

Cost: roughly 400 model calls per full run. On Groq's free tier that is a
large share of a day's token allowance; use --sets to run less.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

RESULTS_DIR = Path(__file__).resolve().parents[2] / "eval-runs" / "model"
HOTEL_NAME = "Juniper House (model eval)"
SETS = ("en", "ne_romanized", "ne_devanagari", "fresh")
#: A spent quota with longer than this to wait stops the run (a daily
#: limit); a shorter one (a per-minute limit) is waited out.
LONG_WAIT_S = 120.0
#: Outcomes from best to worst, for "better" and "worse". A correct decline
#: (an unsupported question declined) is "ok", so declining one that used to
#: be answered wrongly is better, not worse.
RANK = {"ok": 0, "miss": 1, "refused": 2, "HALLUCINATION": 3}
#: Saved runs from before 13 Dec scored a correct decline as "refused".
SCORING = 2


# --- comparison: pure, so it is tested without a model ----------------------


def case_sets() -> dict:
    from tests.llm_eval import r5_cases, r5_cases_ne, r5_cases_ne_fresh

    return {
        "en": r5_cases.CASES,
        "ne_romanized": r5_cases_ne.CASES_NE_ROMANIZED,
        "ne_devanagari": r5_cases_ne.CASES_NE_DEVANAGARI,
        "fresh": r5_cases_ne_fresh.CASES_NE_FRESH,
    }


def rescore(run: dict) -> dict:
    """A run saved before correct declines counted as "ok", scored the way
    runs are now. Its "refused" on a case where declining is right can only
    have been a correct decline: no hallucination (that would outrank it),
    and no intent to miss."""
    if run.get("scoring", 1) >= SCORING:
        return run
    declines = {
        name: {c.id for c in cases if c.declining_is_right}
        for name, cases in case_sets().items()
    }
    sets = {}
    for name, data in run.get("sets", {}).items():
        cases = {
            case_id: "ok" if outcome == "refused" and case_id in declines.get(name, ()) else outcome
            for case_id, outcome in data["cases"].items()
        }
        sets[name] = {**data, "cases": cases, "totals": totals(cases)}
    return {**run, "sets": sets, "scoring": SCORING}


@dataclass
class Change:
    set_name: str
    case_id: str
    before: str
    after: str
    #: Either run's turns for this case partly ran on rules.
    fell_back: bool = False

    @property
    def worse(self) -> bool:
        return RANK[self.after] > RANK[self.before]


def totals(cases: dict[str, str]) -> dict[str, int]:
    out = {outcome: 0 for outcome in RANK}
    for outcome in cases.values():
        out[outcome] += 1
    return out


def compare(previous: dict, current: dict) -> list[Change]:
    """Every case whose outcome differs between two saved runs."""
    changes = []
    for set_name, now in current["sets"].items():
        before = previous.get("sets", {}).get(set_name)
        if not before:
            continue
        for case_id, outcome in now["cases"].items():
            was = before["cases"].get(case_id)
            if was is not None and was != outcome:
                fell_back = case_id in now.get("fell_back", {}) or case_id in before.get(
                    "fell_back", {}
                )
                changes.append(Change(set_name, case_id, was, outcome, fell_back))
    return changes


def last_run(directory: Path, *, models: str, exclude: Path | None = None) -> dict | None:
    """The newest saved run that used the same models, or None."""
    if not directory.exists():
        return None
    for path in sorted(directory.glob("*.json"), reverse=True):
        if path == exclude:
            continue
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if run.get("models") == models and not run.get("incomplete"):
            return rescore(run)
    return None


def summary(previous: dict | None, current: dict) -> str:
    lines = [f"## Model eval — {current['models']}  ({current['when']}, {current['commit']})", ""]
    if current.get("incomplete"):
        lines += [
            f"**INCOMPLETE: stopped at {current['incomplete']}.** A model's quota is "
            f"spent ({', '.join(current.get('quota_spent', []))}). The sets below are "
            "partial, and this run will not be compared with later ones. Run again "
            "once the quota resets.",
            "",
        ]
    lines.append("ok counts correct declines; refused is declining what could have been answered.")
    lines.append("")
    lines.append("| set | ok | refused | miss | hallucination | vs last run (ok) |")
    lines.append("|---|---|---|---|---|---|")
    for set_name, data in current["sets"].items():
        t = data["totals"]
        delta = ""
        if previous and set_name in previous.get("sets", {}):
            was = previous["sets"][set_name]["totals"]["ok"]
            delta = f"{was} → {t['ok']} ({t['ok'] - was:+d})"
        lines.append(
            f"| {set_name} | {t['ok']} | {t['refused']} | {t['miss']} | "
            f"{t['HALLUCINATION']} | {delta or 'no earlier run'} |"
        )
    lines.append("")
    fell_back = current["fallbacks"]
    if fell_back:
        lines.append(
            f"**{fell_back} model call(s) fell back to rules during this run** "
            "(rate limit or provider error). Those turns measured the keyless "
            "path, not the model:"
        )
        for set_name, data in current["sets"].items():
            for case_id, turns in data.get("fell_back", {}).items():
                lines.append(
                    f"- {set_name} {case_id} ({data['cases'][case_id]}): {', '.join(turns)}"
                )
    else:
        lines.append("No model call fell back to rules.")
    if previous is None:
        lines.append("\nNo earlier run with these models to compare with.")
        return "\n".join(lines) + "\n"
    lines.append(f"\nCompared with {previous['when']} ({previous['commit']}):")
    changes = compare(previous, current)
    if not changes:
        lines.append("no case changed outcome.")
    for label, picked in (
        ("WORSE", [c for c in changes if c.worse]),
        ("better", [c for c in changes if not c.worse]),
    ):
        for c in picked:
            note = " (fell back to rules; not the model's answer alone)" if c.fell_back else ""
            lines.append(f"- {label}: {c.set_name} {c.case_id}: {c.before} → {c.after}{note}")
    return "\n".join(lines) + "\n"


# --- the run -----------------------------------------------------------------


def long_spent(exhausted: dict[str, float]) -> list[str]:
    """Models whose spent quota is too far off to wait for."""
    return sorted(m for m, left in exhausted.items() if left > LONG_WAIT_S)


def _stop_or_wait(model_router) -> bool:
    """Before each case: stop on a long wait, sit out a short one."""
    spent = model_router.exhausted()
    if long_spent(spent):
        return True
    if spent:
        import time
        time.sleep(max(spent.values()) + 0.5)
    return False


def _commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True,
            text=True, check=True, timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return os.environ.get("GIT_COMMIT", "unknown")


async def run(set_names: list[str], *, pace: float) -> dict:
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.demo import load as demo_load
    from conversa.core import model_router
    from conversa.core.config import settings
    from conversa.dialog.models import AiRequest, Conversation
    from tests.llm_eval import r5_eval

    cases = case_sets()
    models = (
        f"chat={model_router.CHAT_PROVIDER}:{model_router.CHAT_MODEL} "
        f"fast={model_router.FAST_PROVIDER}:{model_router.FAST_MODEL}"
    )
    engine = create_async_engine(settings.database_url)
    conn = await engine.connect()
    trans = await conn.begin()
    db = AsyncSession(bind=conn, expire_on_commit=False)
    result: dict = {"models": models, "when": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "commit": _commit(), "scoring": SCORING, "sets": {}}
    try:
        loaded = await demo_load.load(db, name=HOTEL_NAME)
        spent = lambda: _stop_or_wait(model_router)  # noqa: E731
        for set_name in set_names:
            if long_spent(model_router.exhausted()):
                break
            print(f"... {set_name} ({len(cases[set_name])} cases)", flush=True)
            results = await r5_eval.run(
                db, hotel_id=loaded.hotel_id, pace=pace, cases=cases[set_name],
                stop=spent,
            )
            if long_spent(model_router.exhausted()):
                # The case that hit the limit ran partly on rules; drop it.
                results = results[:-1]
                result["incomplete"] = f"{set_name} after {len(results)} of {len(cases[set_name])} cases"
                result["quota_spent"] = long_spent(model_router.exhausted())
            by_case = {r.case.id: r.outcome for r in results}
            result["sets"][set_name] = {
                "cases": by_case,
                "totals": totals(by_case),
                "hallucinations": [
                    {"case": r.case.id, "said": r.hallucinated, "reply": r.reply[:300]}
                    for r in results if r.hallucinated
                ],
                # Every reply, so a verdict can be checked afterwards. The 9 Dec
                # baseline kept only outcomes, and whether its misses were the
                # model's or the judge's could only be guessed by re-running.
                "replies": {r.case.id: r.reply for r in results},
                # Which turns ran on rules, per case; only cases with any.
                "fell_back": {r.case.id: r.fell_back for r in results if r.fell_back},
            }
        result["fallbacks"] = (
            await db.execute(
                select(func.count(AiRequest.id))
                .join(Conversation, Conversation.id == AiRequest.conversation_id)
                .where(
                    Conversation.hotel_id == loaded.hotel_id,
                    AiRequest.degraded_from.is_not(None),
                )
            )
        ).scalar_one()
    finally:
        await db.close()
        await trans.rollback()
        await conn.close()
        await engine.dispose()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("--sets", default=",".join(SETS),
                        help=f"comma-separated, from: {', '.join(SETS)}")
    parser.add_argument("--pace", type=float, default=2.0,
                        help="seconds between turns, to stay under rate limits")
    args = parser.parse_args(argv)
    set_names = [s.strip() for s in args.sets.split(",") if s.strip()]
    unknown = [s for s in set_names if s not in SETS]
    if unknown:
        parser.error(f"unknown set(s): {', '.join(unknown)}")

    from conversa.core import model_router
    if not model_router.fast_available() or model_router.CHAT_PROVIDER == "extractive":
        print(
            "No model is configured (AI_CHAT_PROVIDER / AI_FAST_PROVIDER in .env), "
            "so this would measure the keyless path - which CI already gates. "
            "Set a provider and key, then run it again.",
            file=sys.stderr,
        )
        return 2

    current = asyncio.run(run(set_names, pace=args.pace))
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / (current["when"].replace(":", "").replace("+0000", "Z") + ".json")
    previous = last_run(RESULTS_DIR, models=current["models"])
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")

    print()
    print(summary(previous, current))
    for set_name, data in current["sets"].items():
        for h in data["hallucinations"]:
            print(f"HALLUCINATION {set_name} {h['case']}: said {h['said']} in {h['reply']!r}")
    print(f"Saved: backend/eval-runs/model/{path.name}")
    hallucinated = sum(d["totals"]["HALLUCINATION"] for d in current["sets"].values())
    if hallucinated:
        return 1
    return 3 if current.get("incomplete") else 0


if __name__ == "__main__":
    sys.exit(main())
