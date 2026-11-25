#!/usr/bin/env python3
"""Measure search quality and speed on the M3 retrieval question set (guide section 8).

Every question in the set goes through the same search that `scopecraft vault
search` and the `search_vault` tool use. For each one the report says whether an
official docs note judged relevant is in the top k, and how long the query took.

Needs a config whose vault holds the synced docs and whose search index is built:

    SCOPECRAFT_CONFIG=<config.yaml> .venv/bin/python scripts/eval_retrieval.py

Options:
    --questions FILE  question set (default: tests/fixtures/retrieval/questions.yaml)
    --timing-only     print query times only, not which notes were found
    --check-paths     check that every `relevant` glob matches a note in the vault
    --repeat N        run each query N times and report the median time (default 3)

Exit status: 0 when the hit rate meets the set's target, 1 when it does not,
2 when the set, the config or the index cannot be used.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scopecraft.config.loader import ConfigError, load_global
from scopecraft.config.models import GlobalConfig
from scopecraft.util import paths
from scopecraft.vault.index import SOURCE_DOCS, SearchIndexError
from scopecraft.vault.layout import ExcludeMatcher
from scopecraft.vault.search import search

DEFAULT_QUESTIONS = Path(__file__).resolve().parents[1] / "tests/fixtures/retrieval/questions.yaml"


@dataclass(frozen=True)
class Question:
    id: str
    topic: str
    question: str
    relevant: tuple[str, ...]


@dataclass(frozen=True)
class QuestionSet:
    release: str
    k: int
    target: float
    questions: tuple[Question, ...]


@dataclass(frozen=True)
class Outcome:
    question: Question
    rank: int | None  # position of the first relevant official note, or None
    paths: tuple[str, ...]
    milliseconds: float


@dataclass
class Report:
    question_set: QuestionSet
    outcomes: list[Outcome] = field(default_factory=list)

    @property
    def hits(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.rank is not None)

    @property
    def hit_rate(self) -> float:
        return self.hits / len(self.outcomes) if self.outcomes else 0.0

    @property
    def target_met(self) -> bool:
        return self.hit_rate >= self.question_set.target

    def times(self) -> list[float]:
        return sorted(outcome.milliseconds for outcome in self.outcomes)

    def p95(self) -> float:
        times = self.times()
        return times[max(0, math.ceil(0.95 * len(times)) - 1)] if times else 0.0


def _require(data: dict[str, Any], key: str, kind: type, where: str) -> Any:
    value = data.get(key)
    if not isinstance(value, kind) or isinstance(value, bool):
        raise ValueError(f"{where}: '{key}' must be a {kind.__name__}")
    return value


def load_questions(path: Path) -> QuestionSet:
    """Read and check a question set; raise ValueError with the problem."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: must be a mapping")
    raw = data.get("questions")
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path}: 'questions' must be a non-empty list")
    questions: list[Question] = []
    for index, item in enumerate(raw):
        where = f"{path} questions[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where}: must be a mapping")
        relevant = item.get("relevant")
        if (
            not isinstance(relevant, list)
            or not relevant
            or not all(isinstance(glob, str) and glob for glob in relevant)
        ):
            raise ValueError(f"{where}: 'relevant' must be a non-empty list of globs")
        questions.append(
            Question(
                id=_require(item, "id", str, where),
                topic=_require(item, "topic", str, where),
                question=_require(item, "question", str, where),
                relevant=tuple(relevant),
            )
        )
    if len({q.id for q in questions}) != len(questions):
        raise ValueError(f"{path}: question ids must be unique")
    target = data.get("target")
    if not isinstance(target, float | int) or isinstance(target, bool) or not 0 < target <= 1:
        raise ValueError(f"{path}: 'target' must be a number above 0 and at most 1")
    return QuestionSet(
        release=_require(data, "release", str, str(path)),
        k=_require(data, "k", int, str(path)),
        target=float(target),
        questions=tuple(questions),
    )


def first_relevant(question: Question, release: str, hits: list[tuple[str, str]]) -> int | None:
    """1-based position of the first official note matching the question's globs."""
    matcher = ExcludeMatcher(question.relevant)
    prefix = f"{release}/"
    for position, (path, source) in enumerate(hits, 1):
        if (
            source == SOURCE_DOCS
            and path.startswith(prefix)
            and matcher.matches(path[len(prefix) :])
        ):
            return position
    return None


def evaluate(config: GlobalConfig, question_set: QuestionSet, repeat: int = 3) -> Report:
    """Run every question `repeat` times; raises SearchIndexError if there is no index."""
    report = Report(question_set)
    for question in question_set.questions:
        times: list[float] = []
        hits: list[tuple[str, str]] = []
        for _ in range(max(1, repeat)):
            result = search(
                config, question.question, release=question_set.release, k=question_set.k
            )
            times.append(result.seconds * 1000)
            hits = [(hit.path, hit.source) for hit in result.hits]
        rank = first_relevant(question, question_set.release, hits)
        report.outcomes.append(
            Outcome(question, rank, tuple(path for path, _ in hits), statistics.median(times))
        )
    return report


def unmatched_globs(config: GlobalConfig, question_set: QuestionSet) -> list[str]:
    """`relevant` globs that match no note in the release folder (likely typos)."""
    release_dir = paths.expand(config.docs.vault_path) / question_set.release
    notes = [p.relative_to(release_dir).as_posix() for p in release_dir.rglob("*.md")]
    problems: list[str] = []
    for question in question_set.questions:
        for glob in question.relevant:
            matcher = ExcludeMatcher([glob])
            if not any(matcher.matches(note) for note in notes):
                problems.append(f"{question.id}: {glob}")
    return problems


def print_report(report: Report, *, timing_only: bool) -> None:
    question_set = report.question_set
    for outcome in report.outcomes:
        question = outcome.question
        rank = "-" if outcome.rank is None else str(outcome.rank)
        if timing_only:
            print(f"{question.id}  {outcome.milliseconds:6.1f} ms  {question.topic}")
            continue
        print(f"{question.id}  rank {rank:>2}  {outcome.milliseconds:6.1f} ms  {question.topic}")
        for position, path in enumerate(outcome.paths, 1):
            mark = "*" if position == outcome.rank else " "
            print(f"      {mark} {position}. {path}")
    times = report.times()
    print(
        f"\nQuery time over {len(times)} questions: median {statistics.median(times):.1f} ms, "
        f"p95 {report.p95():.1f} ms, max {times[-1]:.1f} ms"
    )
    if not timing_only:
        verdict = "met" if report.target_met else "NOT met"
        print(
            f"Hit rate: {report.hits}/{len(report.outcomes)} ({report.hit_rate:.0%}) with a "
            f"relevant official note in the top {question_set.k}; "
            f"target {question_set.target:.0%}: {verdict}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--timing-only", action="store_true")
    parser.add_argument("--check-paths", action="store_true")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args(argv)
    try:
        question_set = load_questions(args.questions)
        config = load_global()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ConfigError as exc:
        print(exc.format(), file=sys.stderr)
        return 2
    if args.check_paths:
        problems = unmatched_globs(config, question_set)
        for problem in problems:
            print(f"no note matches {problem}")
        print(f"{len(problems)} glob(s) match no note")
        return 1 if problems else 0
    try:
        report = evaluate(config, question_set, args.repeat)
    except SearchIndexError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print_report(report, timing_only=args.timing_only)
    return 0 if args.timing_only or report.target_met else 1


if __name__ == "__main__":
    sys.exit(main())
