"""M3 acceptance check on the real docs vault (marked `realvault`; skipped by default).

Run it with a config whose vault holds the synced brazil docs and whose index is
built, using absolute paths (tests run with a temporary HOME):

    SCOPECRAFT_EVAL_CONFIG=<config.yaml> .venv/bin/pytest -m realvault
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from eval_retrieval import DEFAULT_QUESTIONS, evaluate, load_questions, unmatched_globs
from scopecraft.config.loader import load_global

pytestmark = pytest.mark.realvault

#: The query-time bar for "well under a second" (guide section 8).
MAX_P95_MILLISECONDS = 250.0


def test_question_set_meets_the_agreed_target() -> None:
    config_file = os.environ.get("SCOPECRAFT_EVAL_CONFIG", "")
    if not config_file:
        pytest.skip("set SCOPECRAFT_EVAL_CONFIG to a config with a synced, indexed real vault")
    config = load_global(Path(config_file))
    question_set = load_questions(DEFAULT_QUESTIONS)
    assert unmatched_globs(config, question_set) == []
    report = evaluate(config, question_set)
    misses = [o.question.id for o in report.outcomes if o.rank is None]
    assert report.target_met, f"hit rate {report.hit_rate:.0%}; missed {misses}"
    assert report.p95() < MAX_P95_MILLISECONDS
