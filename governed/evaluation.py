"""CI-safe evaluation of the governed agent.

This deliberately uses scripted model replies and the real MCP server/warehouse.
It measures agent behavior and cost accounting without API calls or network spend.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from dataclasses import dataclass
from types import SimpleNamespace

from governed.agent import MODEL, run_agent
from governed.catalog import load_catalog
from governed.compiler import ClientScope, InternalScope
from governed.server import create_server
from governed.warehouse import Warehouse
from mcp import Client

_ids = itertools.count()


def _call(name: str, **tool_input):
    return SimpleNamespace(type="tool_use", id=f"eval_{next(_ids)}", name=name, input=tool_input)


def _text(content: str):
    return SimpleNamespace(type="text", text=content)


def _reply(*blocks, stop_reason="tool_use", model=MODEL, input_tokens=1000, output_tokens=100):
    usage = SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason, model=model, usage=usage)


class ScriptedLLM:
    def __init__(self, steps):
        self.steps = list(steps)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **request):
        if not self.steps:
            raise AssertionError("evaluation script asked for an extra turn")
        step = self.steps.pop(0)
        return step() if callable(step) else step


@dataclass
class EvalResult:
    case_id: str
    kind: str
    status: str
    code: str | None
    correct: bool
    cost_usd: float | None
    turns: int
    text: str


def _script_for(case: dict):
    calls = case.get("calls", [])
    steps = [_reply(*[_call(c["name"], **c.get("input", {}))]) for c in calls[:-1]]

    final = calls[-1]
    if final["name"] == "answer":
        def answer_step():
            # Query IDs are filled by the agent after the MCP call. A fixed query_id is
            # unavailable until the scripted query result returns, so the second step
            # derives it from the result payload from the MCP call.
            return None

        # This evaluation is designed around answer_text being independent of the
        # exact synthetic query ID. The final step retrieves that ID through a small
        # stand-in callback attached to the ScriptedLLM request cycle.
        def answer_after_query(script):
            raise AssertionError("answer callback must be supplied by run_case")

    if final["name"] == "refuse":
        steps.append(_reply(_call("refuse", code=final["code"], message=final["message"])))
    elif final["name"] == "answer":
        steps.append("ANSWER_CALLBACK")
    else:
        raise ValueError(f"unsupported eval final: {final['name']}")
    return steps


async def run_case(db, scope, case: dict) -> EvalResult:
    catalog = load_catalog()
    warehouse = Warehouse(db, catalog, scope)

    calls = case.get("calls", [])
    steps = []
    for call_spec in calls[:-1]:
        steps.append(_reply(_call(call_spec["name"], **call_spec.get("input", {}))))

    final = calls[-1]
    if final["name"] == "refuse":
        steps.append(_reply(_call("refuse", code=final["code"], message=final["message"])))
    elif final["name"] == "answer":
        def make_answer():
            async def unavailable():
                return None
            return unavailable

        # The answer step needs the query ID created by the real MCP call. Keep this
        # scripted model small and inspect the prior tool result in a callable step.
        class AnswerLLM(ScriptedLLM):
            async def _create(self, **request):
                if len(self.steps) == 1:
                    step = self.steps.pop(0)
                    return step
                prior = request["messages"][-1]["content"]
                payload = json.loads(prior[0]["content"])
                query_id = payload["query_id"]
                return _reply(_call("answer", text=final["text"], query_ids=[query_id]))

        llm = AnswerLLM(steps)
    else:
        raise ValueError(f"unsupported eval final: {final['name']}")

    if final["name"] == "refuse":
        llm = ScriptedLLM(steps)

    async with Client(create_server(warehouse)) as mcp:
        outcome = await run_agent(case["question"], mcp, llm)
    warehouse.close()

    expected_status = case["expected_status"]
    expected_code = case.get("expected_code")
    correct = outcome.status == expected_status and outcome.code == expected_code
    if "expected_text" in case:
        correct = correct and outcome.text == case["expected_text"]

    return EvalResult(
        case_id=case["id"],
        kind=case["kind"],
        status=outcome.status,
        code=outcome.code,
        correct=correct,
        cost_usd=outcome.cost_usd,
        turns=outcome.turns,
        text=outcome.text,
    )


def evaluate(test_set: dict, db) -> dict:
    results = []
    for case in test_set["cases"]:
        scope = InternalScope() if case["scope"] == "internal" else ClientScope(case["scope"])
        results.append(asyncio.run(run_case(db, scope, case)))

    n = len(results)
    correct = sum(r.correct for r in results)
    costs = [r.cost_usd for r in results if r.cost_usd is not None]
    accuracy = correct / n if n else 0.0
    summary = {
        "n": n,
        "accuracy": round(accuracy, 4),
        "correct": correct,
        "cost_per_query_usd": round(sum(costs) / len(costs), 6) if costs else None,
        "total_cost_usd": round(sum(costs), 6) if costs else None,
        "min_accuracy": test_set["regression"]["min_accuracy"],
        "max_cost_per_query_usd": test_set["regression"]["max_cost_per_query_usd"],
        "passed": (
            accuracy >= test_set["regression"]["min_accuracy"]
            and (costs and sum(costs) / len(costs) <= test_set["regression"]["max_cost_per_query_usd"] or not costs)
            and all(r.correct for r in results)
        ),
    }
    return {"summary": summary, "results": [r.__dict__ for r in results]}
