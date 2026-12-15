"""The agent loop, with a scripted stand-in for Claude and the real MCP server.

No test calls the API: each script fixes what the "model" says, and the tests check what
code does with it.
"""

import asyncio
import itertools
import json
import logging
from types import SimpleNamespace

import pytest
from mcp import Client

from governed.agent import ANSWER, MODEL, REFUSE, run_agent
from governed.server import create_server

_ids = itertools.count()


def call(name, **tool_input):
    return SimpleNamespace(type="tool_use", id=f"tu_{next(_ids)}", name=name, input=tool_input)


def text(content):
    return SimpleNamespace(type="text", text=content)


def reply(*blocks, stop=None, model=MODEL, input_tokens=1000, output_tokens=100):
    stop = stop or ("tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn")
    usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                            cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return SimpleNamespace(content=list(blocks), stop_reason=stop, model=model, usage=usage)


class Script:
    """Stands in for anthropic.AsyncAnthropic. Each step is a reply, or a function of the
    tool results so far that returns one, so a step can cite a query_id it just received."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **request):
        self.requests.append({**request, "messages": list(request["messages"])})
        if not self.steps:
            raise AssertionError("the loop asked for more turns than scripted")
        step = self.steps.pop(0)
        return step(self) if callable(step) else step

    def results(self, tool):
        """Payloads the server returned for `tool`, in order."""
        messages = self.requests[-1]["messages"]
        calls = {b.id: b.name for m in messages if m["role"] == "assistant" for b in m["content"]
                 if b.type == "tool_use"}
        return [json.loads(r["content"]) for m in messages if m["role"] == "user" and isinstance(m["content"], list)
                for r in m["content"] if calls.get(r["tool_use_id"]) == tool and not r["is_error"]]

    def last_query_id(self):
        return self.results("query_metric")[-1]["query_id"]

    def tool_results(self):
        return [r for m in self.requests[-1]["messages"] if m["role"] == "user" and isinstance(m["content"], list)
                for r in m["content"]]


def ask(warehouse, script, question="What's our completion rate by course?", **options):
    async def go():
        async with Client(create_server(warehouse)) as mcp:
            return await run_agent(question, mcp, script, **options)

    return asyncio.run(go())


QUERY = call("query_metric", metric="completion_rate", dimensions=["course"])


def answer_with(answer_text):
    return lambda s: reply(call("answer", text=answer_text, query_ids=[s.last_query_id()]))


def test_answer_with_numbers_from_the_query_is_delivered_with_its_source(acme):
    # Acme: Food Handler 1 of 2 completed, Forklift 1 of 2 completed (tiny dataset).
    script = Script(reply(QUERY), answer_with("Food Handler is at 50% and Forklift at 50%."))
    out = ask(acme, script)
    assert (out.status, out.code, out.turns) == ("answered", None, 2)
    assert out.text == "Food Handler is at 50% and Forklift at 50%."
    [source] = out.citations
    assert (source["metric"], source["version"], source["as_of"]) == ("completion_rate", 1, "2026-06-30")
    assert "SELECT" in source["sql"]


def test_request_shape(acme):
    script = Script(reply(QUERY), answer_with("Both courses are at 50%."))
    ask(acme, script)
    request = script.requests[0]
    names = [t["name"] for t in request["tools"]]
    assert names == ["list_metrics", "describe_metric", "query_metric", "answer", "refuse"]
    assert ANSWER in request["tools"] and REFUSE in request["tools"]
    assert not any("sql" in t["input_schema"].get("properties", {}) for t in request["tools"])
    assert request["model"] == MODEL and request["output_config"] == {"effort": "medium"}
    assert request["fallbacks"] == "default" and request["betas"] == ["server-side-fallback-2026-07-01"]
    assert "approved metric definitions only" in request["system"]  # the server's own instructions


def test_made_up_number_is_sent_back_and_corrected(acme):
    script = Script(
        reply(QUERY),
        answer_with("Food Handler is at 62% and Forklift at 50%."),
        answer_with("Food Handler is at 50% and Forklift at 50%."),
    )
    out = ask(acme, script)
    assert (out.status, out.rejected_answers, out.turns) == ("answered", 1, 3)
    rejection = script.tool_results()[-1]
    assert rejection["is_error"] and "62%" in rejection["content"]


def test_derived_total_is_rejected(acme):
    script = Script(reply(QUERY), answer_with("Across both courses, 100% in total."),
                    answer_with("Both courses are at 50%."))
    assert ask(acme, script).rejected_answers == 1


@pytest.mark.parametrize("query_ids", [[], ["not-a-query"]])
def test_answer_must_cite_a_successful_query(acme, query_ids):
    script = Script(reply(QUERY), reply(call("answer", text="Both are at 50%.", query_ids=query_ids)),
                    answer_with("Both are at 50%."))
    out = ask(acme, script)
    assert (out.status, out.rejected_answers) == ("answered", 1)


def test_unverifiable_answers_never_reach_the_user(acme):
    bad = answer_with("Food Handler is at 99%.")
    out = ask(acme, Script(reply(QUERY), bad, bad, bad), max_rejected=2)
    assert (out.status, out.code) == ("failed", "ungrounded_answer")
    assert "99" not in out.text and out.citations == []


def test_undefined_metric_is_refused(acme):
    script = Script(
        reply(call("query_metric", metric="engagement")),
        reply(call("refuse", code="undefined_metric", message="Engagement has no approved definition.")),
    )
    out = ask(acme, script, question="What's our learner engagement?")
    assert (out.status, out.code, out.text) == ("refused", "undefined_metric", "Engagement has no approved definition.")
    server_refusal = script.tool_results()[0]
    assert server_refusal["is_error"] and json.loads(server_refusal["content"])["code"] == "undefined_metric"


def test_refusal_cannot_slip_in_a_number(acme):
    script = Script(
        reply(call("refuse", code="undefined_metric", message="Not defined, but engagement is about 70%.")),
        reply(call("refuse", code="undefined_metric", message="Engagement has no approved definition.")),
    )
    out = ask(acme, script, question="What's our learner engagement?")
    assert (out.status, out.turns) == ("refused", 2)


def test_the_model_cannot_reach_another_client(acme):
    script = Script(
        reply(call("query_metric", metric="completion_rate", filters={"client": "Bolt"}),
              call("query_metric", metric="completion_rate", client_id="B")),
        reply(call("refuse", code="not_permitted", message="I can only show your organization's data.")),
    )
    out = ask(acme, script, question="What's Bolt's completion rate?")
    assert out.status == "refused"
    assert [json.loads(r["content"])["code"] for r in script.tool_results()] == ["invalid_filter", "invalid_argument"]


def test_text_without_a_tool_call_is_nudged(acme):
    script = Script(reply(text("Let me think about that.")), reply(QUERY), answer_with("Both are at 50%."))
    out = ask(acme, script)
    assert out.status == "answered"
    assert script.requests[1]["messages"][-1] == {"role": "user", "content": "Reply by calling answer or refuse."}


def test_turn_budget_ends_the_run(acme):
    script = Script(*[reply(QUERY)] * 3)
    out = ask(acme, script, max_turns=3)
    assert (out.status, out.code, out.turns) == ("failed", "turn_budget", 3)


@pytest.mark.parametrize("stop, code", [("refusal", "model_refusal"), ("max_tokens", "max_tokens")])
def test_stop_reasons_end_the_run(acme, stop, code):
    out = ask(acme, Script(reply(text("..."), stop=stop)))
    assert (out.status, out.code) == ("failed", code)


def test_tokens_and_cost_are_counted(acme):
    script = Script(reply(QUERY, input_tokens=2000, output_tokens=200),
                    lambda s: reply(call("answer", text="Both are at 50%.", query_ids=[s.last_query_id()]),
                                    input_tokens=3000, output_tokens=100))
    out = ask(acme, script)
    assert out.usage["input_tokens"] == 5000 and out.usage["output_tokens"] == 300
    assert out.cost_usd == pytest.approx((5000 * 4 + 300 * 20) / 1e6)  # Opus 5.5: $4 in, $20 out


def test_unknown_model_price_is_reported_as_unknown(acme):
    script = Script(reply(QUERY, model="claude-new"), answer_with("Both are at 50%."))
    assert ask(acme, script).cost_usd is None


def test_each_question_writes_one_audit_line(acme, caplog):
    script = Script(reply(QUERY), answer_with("Both are at 50%."))
    with caplog.at_level(logging.INFO, "governed.agent"):
        out = ask(acme, script)
    [line] = [json.loads(r.message) for r in caplog.records if r.name == "governed.agent"]
    assert line["status"] == "answered" and line["query_ids"] == [out.citations[0]["query_id"]]
    assert line["cost_usd"] == out.cost_usd


def test_high_impact_answer_is_held_for_human_review(internal):
    script = Script(
        reply(call("query_metric", metric="return_on_ad_spend", dimensions=["channel"])),
        lambda s: reply(call("answer",
                             text="The return on ad spend is available from the approved metrics.",
                             query_ids=[s.last_query_id()])),
    )
    out = ask(internal, script, question="What's return on ad spend by channel?")
    assert out.status == "pending_review"
    assert out.code == "human_review_required"
    assert out.review_required and out.review_status == "pending"
    assert out.draft_text == "The return on ad spend is available from the approved metrics."
    assert "held for human review" in out.text
