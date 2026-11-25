"""Tests for the retrieval evaluation script itself (synthetic data, no real vault)."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval_retrieval import (
    DEFAULT_QUESTIONS,
    Outcome,
    Question,
    QuestionSet,
    Report,
    evaluate,
    first_relevant,
    load_questions,
    main,
    unmatched_globs,
)
from scopecraft.vault.index import rebuild_index
from vault_notes import make_config, seed_vault


def test_the_committed_question_set_is_valid() -> None:
    question_set = load_questions(DEFAULT_QUESTIONS)
    assert len(question_set.questions) == 20
    assert (question_set.release, question_set.k, question_set.target) == ("brazil", 5, 0.7)
    assert all(q.relevant for q in question_set.questions)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[]", "must be a mapping"),
        ("release: brazil\nk: 5\ntarget: 0.7\nquestions: []\n", "non-empty list"),
        (
            "release: brazil\nk: 5\ntarget: 1.5\nquestions:\n"
            "  - {id: a, topic: t, question: q, relevant: ['x.md']}\n",
            "'target' must be a number",
        ),
        (
            "release: brazil\nk: 5\ntarget: 0.7\nquestions:\n"
            "  - {id: a, topic: t, question: q, relevant: []}\n",
            "'relevant' must be a non-empty list",
        ),
        (
            "release: brazil\nk: 5\ntarget: 0.7\nquestions:\n"
            "  - {id: a, topic: t, question: q, relevant: ['x.md']}\n"
            "  - {id: a, topic: t, question: q, relevant: ['y.md']}\n",
            "ids must be unique",
        ),
        (
            "release: brazil\nk: true\ntarget: 0.7\nquestions:\n"
            "  - {id: a, topic: t, question: q, relevant: ['x.md']}\n",
            "'k' must be a int",
        ),
    ],
)
def test_bad_question_sets_are_refused(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "questions.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_questions(path)


def test_first_relevant_counts_only_official_notes_of_the_release() -> None:
    question = Question("q", "t", "?", ("**/c_GlideAjaxAPI.md", "build/rules.md"))
    hits = [
        ("custom/c_GlideAjaxAPI.md", "custom"),
        ("yokohama/api/c_GlideAjaxAPI.md", "docs"),
        ("brazil/build/other.md", "docs"),
        ("brazil/api/c_GlideAjaxAPI.md", "docs"),
    ]
    assert first_relevant(question, "brazil", hits) == 4
    assert first_relevant(question, "brazil", [("brazil/build/rules.md", "docs")]) == 1
    assert first_relevant(question, "brazil", [("brazil/x/build/rules.md", "docs")]) is None


def test_report_numbers() -> None:
    question_set = QuestionSet("brazil", 5, 0.7, ())
    report = Report(question_set)
    for i, rank in enumerate([1, None, 3, 2, None, 1, 1, 4, 5, 1]):
        report.outcomes.append(Outcome(Question(f"q{i}", "t", "?", ("x",)), rank, (), float(i)))
    assert (report.hits, report.hit_rate, report.target_met) == (8, 0.8, True)
    assert report.p95() == 9.0


def test_evaluate_and_check_paths_on_a_synthetic_vault(tmp_path: Path) -> None:
    seed_vault(tmp_path / "vault")
    config = make_config(tmp_path)
    rebuild_index(config)
    question_set = QuestionSet(
        "brazil",
        5,
        0.5,
        (
            Question("a", "GlideAjax", "How does getXMLAnswer work?", ("**/glide-ajax-api.md",)),
            Question("b", "Rules", "When do async business rules run?", ("build/missing.md",)),
        ),
    )
    report = evaluate(config, question_set, repeat=2)
    assert [o.rank for o in report.outcomes] == [1, None]
    assert report.target_met
    assert all(o.milliseconds < 1000 for o in report.outcomes)
    assert unmatched_globs(config, question_set) == ["b: build/missing.md"]


def test_main_exit_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_vault(tmp_path / "vault")
    rebuild_index(make_config(tmp_path))
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        f"docs:\n  vaultPath: {tmp_path / 'vault'}\n  clonePath: {tmp_path / 'cache'}\n"
        f"search:\n  indexPath: {tmp_path / 'index'}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(config_file))
    questions = tmp_path / "questions.yaml"
    questions.write_text(
        "release: brazil\nk: 5\ntarget: 1.0\nquestions:\n"
        "  - {id: a, topic: t, question: getXMLAnswer callback, "
        "relevant: ['**/glide-ajax-api.md']}\n",
        encoding="utf-8",
    )
    assert main(["--questions", str(questions), "--repeat", "1"]) == 0
    questions.write_text(questions.read_text().replace("glide-ajax-api", "nothing"))
    assert main(["--questions", str(questions), "--repeat", "1"]) == 1
    assert main(["--questions", str(questions), "--timing-only"]) == 0
    assert main(["--questions", str(questions), "--check-paths"]) == 1
    assert main(["--questions", str(tmp_path / "missing.yaml")]) == 2
