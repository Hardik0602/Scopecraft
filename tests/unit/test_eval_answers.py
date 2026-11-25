"""Tests for scripts/eval_answers.py on the synthetic vault, with a fake local model."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

import eval_answers as ea
from scopecraft.config.models import GlobalConfig
from scopecraft.doctor import Check, Status
from scopecraft.vault.index import rebuild_index
from vault_notes import make_config, seed_vault

GLIDE_AJAX = "brazil/api-reference/glide-ajax-api.md"
GET_XML = "GlideAjax - getXMLAnswer(Function callback)"


@pytest.fixture
def config(tmp_path: Path) -> GlobalConfig:
    seed_vault(tmp_path / "vault")
    cfg = make_config(tmp_path)
    rebuild_index(cfg)
    return cfg


@pytest.fixture
def reader(config: GlobalConfig) -> ea.VaultReader:
    return ea.VaultReader(config, section_chars=3000, note_chars=2000)


def _question(**overrides: Any) -> ea.AnswerQuestion:
    data: dict[str, Any] = {
        "id": "a01",
        "topic": "GlideAjax",
        "question": "How do I use GlideAjax getXMLAnswer?",
        "search": "GlideAjax getXMLAnswer",
        "expect": (("AbstractAjaxProcessor",), ("getXMLAnswer",)),
        "avoid": ("AbstractAjaxWorkflow",),
    }
    data.update(overrides)
    return ea.AnswerQuestion(**data)


# --- question set and signals ----------------------------------------------------------


def test_shipped_question_set_loads() -> None:
    questions = ea.load_questions(ea.DEFAULT_QUESTIONS)
    assert 8 <= len(questions) <= 12
    assert len({q.id for q in questions}) == len(questions)
    assert all(q.expect and q.search for q in questions)
    # The fixed queries must not give the answer away: an expected name may be in the
    # query only when the question itself already names it.
    for q in questions:
        for options in q.expect:
            for name in options:
                if len(name) > 6 and name.casefold() not in q.question.casefold():
                    assert name.casefold() not in q.search.casefold(), (q.id, name)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"questions": []},
        {"questions": [{"id": "x", "topic": "t", "search": "s", "question": "q"}]},
        {"questions": [{"id": "x", "topic": "t", "question": "q", "expect": [["a"]]}]},
        {
            "questions": [
                {"id": "x", "topic": "t", "search": "s", "question": "q", "expect": ["no"]}
            ]
        },
        {
            "questions": [
                {"id": "x", "topic": "t", "search": "s", "question": "", "expect": [["a"]]}
            ]
        },
        {
            "questions": [
                {"id": "x", "topic": "t", "search": "s", "question": "q", "expect": [["a"]]},
                {"id": "x", "topic": "t", "search": "s", "question": "q", "expect": [["a"]]},
            ]
        },
    ],
)
def test_bad_question_sets_are_rejected(tmp_path: Path, data: dict[str, Any]) -> None:
    path = tmp_path / "q.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError):
        ea.load_questions(path)


def test_signals_count_alternatives_and_invented_names() -> None:
    question = _question(expect=(("addDaysUTC", "addDaysLocalTime"), ("GlideDateTime",)))
    sig = ea.signals("var d = new GlideDateTime(); d.addDaysLocalTime(3);", question)
    assert (sig.expected_found, sig.expected_total, sig.invented) == (2, 2, ())
    sig = ea.signals("extends AbstractAjaxWorkflow", _question())
    assert sig.expected_found == 0
    assert sig.invented == ("AbstractAjaxWorkflow",)


# --- reading the vault -----------------------------------------------------------------


def test_section_by_heading_and_by_search_line(reader: ea.VaultReader) -> None:
    text = reader.section(GLIDE_AJAX, GET_XML)
    assert text is not None and "asynchronously" in text
    assert reader.section(GLIDE_AJAX, f"GlideAjax - Client > {GET_XML}") == text
    assert reader.section(GLIDE_AJAX, GET_XML.upper()) == text
    assert reader.section(GLIDE_AJAX, "GlideAjax -  getXMLAnswer(Function\xa0callback)") == text


def test_section_without_heading_is_the_first_section(reader: ea.VaultReader) -> None:
    text = reader.section(GLIDE_AJAX, None)
    assert text is not None and "client-callable script include" in text
    # Search results for a note's opening text show only the title.
    assert reader.section(GLIDE_AJAX, "GlideAjax - Client") == text
    assert reader.section(GLIDE_AJAX, "  glideajax - CLIENT ") == text


def test_variant_d_has_the_section_tool_and_its_rule(
    config: GlobalConfig, reader: ea.VaultReader
) -> None:
    post, sent = _fake_model([_text_reply("done")])
    _answer(config, reader, post, "d")
    assert sent[0]["messages"][0]["content"] == "AGENTS" + ea.VARIANT_D_RULE
    assert "read_vault_section" in ea.VARIANT_D_RULE
    assert [t["function"]["name"] for t in sent[0]["tools"]] == [
        "search_vault",
        "read_vault_section",
    ]


def test_unknown_section_or_note(reader: ea.VaultReader) -> None:
    assert reader.section(GLIDE_AJAX, "No such heading") is None
    assert reader.section("brazil/nope.md", None) is None
    assert reader.headings(GLIDE_AJAX) == [
        GET_XML,
        "GlideAjax - addParam(String name, String value)",
    ]


def test_section_is_capped(config: GlobalConfig) -> None:
    small = ea.VaultReader(config, section_chars=30)
    text = small.section(GLIDE_AJAX, GET_XML)
    assert text is not None and len(text) <= 30 and text.endswith("…")


def test_note_is_capped(config: GlobalConfig) -> None:
    text = ea.VaultReader(config, note_chars=120).note(GLIDE_AJAX)
    assert text is not None and len(text) <= 120 and text.endswith("…")


def test_note_reads_only_vault_notes(reader: ea.VaultReader, tmp_path: Path) -> None:
    text = reader.note(GLIDE_AJAX)
    assert text is not None and "client-callable script include" in text
    assert text.startswith("---\nrelease: brazil")  # the file as it is, like OpenCode's read
    (tmp_path / "secret.md").write_text("FAKE-p@ss-001")
    for path in (
        "../secret.md",
        "/etc/hosts",
        ".obsidian/app.json",
        "projects/acme/plan.md",
        "brazil/build/notes.txt",
        "brazil/missing.md",
    ):
        assert reader.note(path) is None, path


def test_variant_a_shows_the_top_section_in_full(reader: ea.VaultReader) -> None:
    text = ea.format_full_top(reader.search("GlideAjax getXMLAnswer"), reader)
    assert f"[1] official docs: {GLIDE_AJAX}" in text
    assert "Calls the processor asynchronously and passes the answer element" in text
    second = text.split("[2] ", 1)[1]
    assert second.startswith("the user's own custom note, NOT official documentation")
    assert "numbat" not in second  # no excerpt for the other results


# --- tools -----------------------------------------------------------------------------


def test_tools_per_variant(reader: ea.VaultReader) -> None:
    section_args = json.dumps({"path": GLIDE_AJAX, "heading": GET_XML})
    assert "not available" in ea.run_tool("baseline", "read_vault_section", section_args, reader)
    assert "asynchronously" in ea.run_tool("b", "read_vault_section", section_args, reader)
    assert "not available" in ea.run_tool("b", "read", json.dumps({"path": GLIDE_AJAX}), reader)
    assert "GlideAjax" in ea.run_tool("c", "read", json.dumps({"path": GLIDE_AJAX}), reader)
    baseline = ea.run_tool("baseline", "search_vault", '{"query": "GlideAjax"}', reader)
    assert baseline.startswith("Docs vault search, release brazil.")


@pytest.mark.parametrize(
    ("name", "arguments", "message"),
    [
        ("search_vault", "not json", "not valid JSON"),
        ("search_vault", "[]", "must be a JSON object"),
        ("search_vault", '{"query": ""}', "'query'"),
        ("read_vault_section", "{}", "'path'"),
        ("read_vault_section", '{"path": "brazil/nope.md"}', "unknown path"),
        ("read_vault_section", json.dumps({"path": GLIDE_AJAX, "heading": "x"}), GET_XML),
    ],
)
def test_tool_problems_come_back_as_text(
    reader: ea.VaultReader, name: str, arguments: str, message: str
) -> None:
    assert message in ea.run_tool("b", name, arguments, reader)


# --- the loop --------------------------------------------------------------------------


def _tool_reply(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {"id": "call_1", "type": "function"}
    call["function"] = {"name": name, "arguments": json.dumps(arguments)}  # type: ignore[assignment]
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 3000}}


def _text_reply(text: str) -> dict[str, Any]:
    message = {"role": "assistant", "content": text}
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 3500}}


def _fake_model(replies: list[dict[str, Any]]) -> tuple[ea.Post, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    def post(body: dict[str, Any]) -> dict[str, Any]:
        sent.append(json.loads(json.dumps(body)))
        return replies[len(sent) - 1]

    return post, sent


def _answer(
    config: GlobalConfig,
    reader: ea.VaultReader,
    post: ea.Post,
    variant: str,
    rounds: int = 4,
    scripted_search: bool = False,
) -> ea.Run:
    return ea.answer_question(
        variant,
        _question(),
        config=config,
        reader=reader,
        post=post,
        agents_text="AGENTS",
        max_rounds=rounds,
        max_tokens=500,
        scripted_search=scripted_search,
    )


def test_loop_runs_tools_then_answers(config: GlobalConfig, reader: ea.VaultReader) -> None:
    post, sent = _fake_model(
        [
            _tool_reply("search_vault", {"query": "GlideAjax getXMLAnswer"}),
            _tool_reply("read_vault_section", {"path": GLIDE_AJAX, "heading": GET_XML}),
            _text_reply(
                "<|channel>thought\n<channel|>Use getXMLAnswer with AbstractAjaxProcessor."
            ),
        ]
    )
    run = _answer(config, reader, post, "b")
    assert run.error == ""
    assert run.answer == "Use getXMLAnswer with AbstractAjaxProcessor."
    assert run.tools_used[0].startswith("search_vault(")
    assert len(run.calls) == 3
    assert all(body["model"] == config.local.model for body in sent)
    assert [t["function"]["name"] for t in sent[0]["tools"]] == [
        "search_vault",
        "read_vault_section",
    ]
    assert sent[0]["messages"][0] == {"role": "system", "content": "AGENTS"}
    tool_messages = [m for m in sent[2]["messages"] if m["role"] == "tool"]
    assert tool_messages[0]["content"].startswith("Docs vault search")
    assert "asynchronously" in tool_messages[1]["content"]


def test_variant_c_adds_the_rule_and_the_read_tool(
    config: GlobalConfig, reader: ea.VaultReader
) -> None:
    post, sent = _fake_model([_text_reply("done")])
    _answer(config, reader, post, "c")
    assert sent[0]["messages"][0]["content"] == "AGENTS" + ea.VARIANT_C_RULE
    assert [t["function"]["name"] for t in sent[0]["tools"]] == ["search_vault", "read"]


def test_scripted_first_search_starts_the_conversation(
    config: GlobalConfig, reader: ea.VaultReader
) -> None:
    post, sent = _fake_model(
        [
            _tool_reply("read_vault_section", {"path": GLIDE_AJAX, "heading": GET_XML}),
            _text_reply("answer"),
        ]
    )
    run = _answer(config, reader, post, "b", scripted_search=True)
    first = sent[0]["messages"]
    assert [m["role"] for m in first] == ["system", "user", "assistant", "tool"]
    call = first[2]["tool_calls"][0]
    assert call["function"] == {
        "name": "search_vault",
        "arguments": json.dumps({"query": "GlideAjax getXMLAnswer"}),
    }
    assert first[3]["tool_call_id"] == call["id"]
    assert first[3]["content"].startswith("Docs vault search, release brazil.")
    assert "tool_choice" not in sent[0]
    assert run.first_search == "GlideAjax getXMLAnswer"
    assert run.tools_used[0].startswith("read_vault_section(")  # only the model's own calls
    assert run.answer == "answer"


def test_scripted_search_uses_the_variant_format(
    config: GlobalConfig, reader: ea.VaultReader
) -> None:
    post, sent = _fake_model([_text_reply("answer")])
    _answer(config, reader, post, "a", scripted_search=True)
    result = sent[0]["messages"][3]["content"]
    assert "Calls the processor asynchronously and passes the answer element" in result


def test_server_rejection_shows_its_message(config: GlobalConfig, reader: ea.VaultReader) -> None:
    def post(body: dict[str, Any]) -> dict[str, Any]:
        raise ea.ServerRejected(400, "Invalid tool_choice")

    run = _answer(config, reader, post, "b")
    assert run.error == "the local server rejected the request: HTTP 400: Invalid tool_choice"


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(400, json={"error": {"message": "Invalid  tool_choice"}}),
            "Invalid tool_choice",
        ),
        (httpx.Response(400, json={"error": "plain error"}), "plain error"),
        (httpx.Response(500, text="oops\nboom"), "oops boom"),
    ],
)
def test_http_post_reports_the_server_message(
    config: GlobalConfig, response: httpx.Response, message: str
) -> None:
    post = ea.http_post(config, transport=httpx.MockTransport(lambda request: response))
    with pytest.raises(ea.ServerRejected) as exc:
        post({"messages": []})
    assert exc.value.status == response.status_code
    assert str(exc.value).endswith(message)


def test_last_round_forbids_more_tools(config: GlobalConfig, reader: ea.VaultReader) -> None:
    post, sent = _fake_model(
        [_tool_reply("search_vault", {"query": "GlideAjax"}), _text_reply("answer")]
    )
    run = _answer(config, reader, post, "baseline", rounds=2)
    assert "tool_choice" not in sent[0]
    assert sent[1]["tool_choice"] == "none"
    assert run.answer == "answer"


def test_model_failure_is_recorded(config: GlobalConfig, reader: ea.VaultReader) -> None:
    def broken(body: dict[str, Any]) -> dict[str, Any]:
        raise ValueError("the reply is not a JSON object")

    run = _answer(config, reader, broken, "a")
    assert "not a JSON object" in run.error
    assert run.answer == ""


def test_main_writes_answers_and_summary(
    tmp_path: Path, config: GlobalConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "docs": {
                    "clonePath": str(tmp_path / "cache"),
                    "vaultPath": str(tmp_path / "vault"),
                    "includeNowSdkExplain": False,
                },
                "search": {"indexPath": str(tmp_path / "index")},
            }
        )
    )
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(config_file))

    def post(body: dict[str, Any]) -> dict[str, Any]:
        return _text_reply("Use AbstractAjaxProcessor and getXMLAnswer.")

    out = tmp_path / "out"
    code = ea.main(
        ["--variants", "baseline,b", "--only", "a01", "--out", str(out), "--label", "t"], post
    )
    assert code == 0
    folder = out / "t"
    assert {p.name for p in folder.iterdir()} == {
        "answers-baseline.md",
        "answers-b.md",
        "runs.jsonl",
        "summary.txt",
    }
    records = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()]
    assert [(r["variant"], r["id"], r["expected_found"]) for r in records] == [
        ("baseline", "a01", 2),
        ("b", "a01", 2),
    ]
    assert all(r["first_search"] == "GlideAjax client script call script include" for r in records)
    assert "baseline: expected names 2/4" in (folder / "summary.txt").read_text()


def test_main_stops_when_lm_studio_is_not_ready(
    tmp_path: Path, config: GlobalConfig, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "docs": {"vaultPath": str(tmp_path / "vault"), "clonePath": str(tmp_path / "c")},
                "search": {"indexPath": str(tmp_path / "index")},
            }
        )
    )
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(config_file))
    monkeypatch.setattr(
        ea,
        "check_local_server",
        lambda _config: Check("local model server", Status.WARN, "not reachable", "start it"),
    )
    out = tmp_path / "out"
    assert ea.main(["--only", "a01", "--out", str(out), "--label", "x"]) == 2
    assert "error: not reachable" in capsys.readouterr().err
    assert not out.exists()


def test_main_rejects_unknown_variant() -> None:
    with pytest.raises(SystemExit):
        ea.main(["--variants", "z"])


def test_main_needs_at_least_one_round() -> None:
    with pytest.raises(SystemExit):
        ea.main(["--max-rounds", "0"])


@pytest.mark.parametrize(
    ("answer", "broken"),
    [
        ("<|channel>thought<tool_call|>", True),
        ("  <|channel>thought", True),
        ("", True),
        ("   \n", True),
        ("Use getXMLAnswer.", False),
        ("Write <|channel> literally", False),
        ('<|tool_call>call:search_vault{query:<|"|>x<|"|>}<tool_call|>', True),
    ],
)
def test_broken_reply_detection(answer: str, broken: bool) -> None:
    assert ea.is_broken_reply(answer, GlobalConfig()) is broken


def test_broken_reply_is_flagged_in_the_run(config: GlobalConfig, reader: ea.VaultReader) -> None:
    post, _sent = _fake_model([_text_reply("<|channel>thought<tool_call|>")])
    run = _answer(config, reader, post, "a", scripted_search=True)
    assert run.broken is True
    assert run.error == ""


def test_main_repeats_each_variant_and_question(
    tmp_path: Path, config: GlobalConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        yaml.safe_dump(
            {
                "docs": {
                    "clonePath": str(tmp_path / "cache"),
                    "vaultPath": str(tmp_path / "vault"),
                    "includeNowSdkExplain": False,
                },
                "search": {"indexPath": str(tmp_path / "index")},
            }
        )
    )
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(config_file))
    replies = iter(
        [_text_reply("Use AbstractAjaxProcessor."), _text_reply("<|channel>thought<tool_call|>")]
        * 4
    )

    def post(body: dict[str, Any]) -> dict[str, Any]:
        return next(replies)

    out = tmp_path / "out"
    argv = ["--variants", "baseline,a", "--only", "a01", "--repeat", "2"]
    assert ea.main([*argv, "--out", str(out), "--label", "r"], post) == 0
    folder = out / "r"
    records = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()]
    # Repeats are the outer loop.
    assert [(r["repeat"], r["variant"]) for r in records] == [
        (1, "baseline"),
        (1, "a"),
        (2, "baseline"),
        (2, "a"),
    ]
    assert [r["broken"] for r in records] == [False, True, False, True]
    summary = (folder / "summary.txt").read_text()
    assert "baseline: expected names 2/8, invented names 0, broken replies 0/2" in summary
    assert "a: expected names 0/8, invented names 0, broken replies 2/2" in summary
    markdown = (folder / "answers-a.md").read_text()
    assert "## a01 (run 1)" in markdown and "## a01 (run 2)" in markdown
    assert "**Broken reply:**" in markdown


def test_main_rejects_zero_repeats() -> None:
    with pytest.raises(SystemExit):
        ea.main(["--repeat", "0"])
