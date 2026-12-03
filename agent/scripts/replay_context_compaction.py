"""Replay fixed C-01 workloads through an Agent checkout with an offline provider.

Set PYTHONPATH to that checkout's agent/src (including when running this file
from the candidate checkout to measure the integration baseline).
"""

import argparse
import ast
import hashlib
import json
import logging
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import MemorySaver

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core, context_compaction
from lingqu_chat_model import LingquChatModel
from tools.web_context import resolve_fetched_page
from yishu.context_budget import _estimate

_ROOT = Path(__file__).resolve().parents[2]
_VOLUME_TOOL = "search_memories"
_PERSON = "0f89140f-f932-4913-822b-29a014000001"
_WEB_TEXT = "一份离线试验页面的合成正文。" * 190
_SELECTIONS = {
    6: ("record_person",),
    9: ("update_memory_summary",),
    15: ("search_knowledge_collections",),
    17: ("export_knowledge_collections", "delete_knowledge_collection"),
}
_WRITES = {
    (1, "save_memory"): ("overtime", None, "十点"),
    (2, "save_memory"): ("emotion", None, "有点堵"),
    (6, "record_person"): ("person", None, _PERSON),
    (7, "record_person"): ("person_order", None, "老三"),
    (9, "update_memory_summary"): ("overtime", "十点", "十一点"),
    (10, "update_memory_summary"): ("overtime", "十一点", "十一点，很累"),
    (11, "delete_memory"): ("emotion", "有点堵", None),
    (14, "save_knowledge_collection"): ("collection", None, "睡眠与情绪"),
    (16, "link_memory_to_collection"): ("collection_link", None, "overtime"),
    (17, "delete_knowledge_collection"): ("collection", "睡眠与情绪", None),
}


def _require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def _cases(workload):
    if workload == "volume":
        topics = ("复查路上", "上班通勤", "周末散步", "老友联系", "家庭聚餐", "搬家计划")
        return [
            (
                f"第{turn:03d}轮，关于{topics[turn % len(topics)]}那天的记录，再和我回顾一下。",
                (_VOLUME_TOOL,) if turn % 3 else (),
            )
            for turn in range(1, 121)
        ]
    tree = ast.parse((_ROOT / "scripts/e2e/run_15_turns.py").read_text(encoding="utf-8"))
    node = next(item for item in tree.body if isinstance(item, ast.AnnAssign) and item.target.id == "TURNS")
    rows = ast.literal_eval(node.value)
    _require(len(rows) == 20, "Expected the 20-case behavior fixture")
    return [
        (query, _SELECTIONS.get(turn, tuple(sorted(expected)))) for turn, (query, expected, _) in enumerate(rows, 1)
    ]


def _response(text="", tool_name=None, argument=""):
    calls = []
    if tool_name:
        calls = [SimpleNamespace(function=SimpleNamespace(name=tool_name, arguments=json.dumps({"fixture": argument})))]
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text, tool_calls=calls),
                finish_reason="tool_calls" if calls else "stop",
            ),
        ],
    )


def _volumes(wire, tools, reserve):
    dynamic = sum(_estimate(message) + 3 for message in wire if message["role"] not in {"system", "developer"})
    system = [message for message in wire if message["role"] in {"system", "developer"}]
    return {
        "dynamic_history": dynamic,
        "complete_input": dynamic
        + sum(_estimate(message) + 3 for message in system)
        + (_estimate(tools) if tools else 0)
        + 3,
        "system_sha256": hashlib.sha256(json.dumps(system, ensure_ascii=False).encode()).hexdigest(),
        "tools_sha256": hashlib.sha256(json.dumps(tools, ensure_ascii=False).encode()).hexdigest(),
        "output_reserve": reserve,
    }


def replay(workload, mode):
    cases = _cases(workload)
    volume = workload == "volume"
    observed_tools, reports = [], []
    side_effects = {}
    layers = Counter()
    summary_calls = 0
    summary_input_total = 0
    chat_input_total = 0
    turn = 0
    request_tokens = {}
    fetch_id = None

    def capture(event, **fields):
        if event == "history_compaction_view":
            layers[fields["layer"]] += 1
        elif event == "history_compacted":
            layers["summary_updates"] += 1

    def build_tool(name):
        def run(fixture: str) -> str:
            _require(
                fixture == (_PERSON if (turn, name) == (7, "record_person") else f"fixture-{turn}"),
                f"Turn {turn}: unexpected fixture argument",
            )
            observed_tools.append(name)
            write = _WRITES.get((turn, name)) if not volume else None
            if write:
                key, previous, next_value = write
                _require(side_effects.get(key) == previous, f"Turn {turn}: invalid fixture write precondition")
                side_effects[key] = next_value
            if volume:
                hits = [
                    {
                        "entry_id": f"fixture-{turn}-{i}",
                        "cite_as": f"S{i}",
                        "text": f"这是第{turn}轮的第{i}条离线记录。"
                        + "那天下午对照手账、照片时间和约定的次序，把需要补充的细节另举一例。" * (6 + i),
                    }
                    for i in range(1, 7)
                ]
                payload = {"status": "grounded", "hits": hits}
            elif name == "fetch_url_content":
                payload = {
                    "success": True,
                    "title": "合成网页",
                    "preview_only": True,
                    "text_content": _WEB_TEXT,
                    "text_length": len(_WEB_TEXT),
                }
            else:
                payload = {"success": True, "receipt": f"合成测试回执 {turn} {name}"}
                if name == "record_person":
                    payload["person_id"] = _PERSON
            return json.dumps(payload, ensure_ascii=False)

        return StructuredTool.from_function(run, name=name, description=f"Offline fixture for {name}.")

    def completion(**kwargs):
        nonlocal request_tokens, summary_calls, summary_input_total, chat_input_total, fetch_id
        wire = kwargs["messages"]
        last = wire[-1]
        tools = kwargs.get("tools", [])
        measured = _volumes(wire, tools, kwargs.get("max_tokens", kwargs.get("max_completion_tokens")))
        if last["role"] == "user" and last["content"].startswith(context_compaction.SUMMARY_TASK):
            summary_calls += 1
            summary_input_total += measured["complete_input"]
            summary = "较早轮次回顾了汇报、家人、近况与记录。"
            # The same fixture also measures revisions before the structured summary format.
            if fields := getattr(context_compaction, "SUMMARY_FIELDS", ()):
                summary = json.dumps(
                    {field: summary if field == "当前状态" else "" for field in fields}, ensure_ascii=False
                )
            return _response(summary)
        chat_input_total += measured["complete_input"]
        query, sequence = cases[turn - 1]
        _require(
            next(item["content"] for item in reversed(wire) if item["role"] == "user") == query,
            f"Turn {turn}: active user message was changed",
        )
        if turn == 7 and not volume:
            _require(
                any(_PERSON in str(item.get("content")) for item in wire if item["role"] == "tool"),
                "Person ID missing from previous receipt",
            )
        if turn == 13 and not volume:
            fetch = next(item for item in wire if item.get("tool_call_id") == fetch_id)
            _require(f"source_call_id={fetch_id}" in fetch["content"], "Page source call ID was lost")
        if turn == 12 and not volume and last["role"] == "tool":
            fetch_id = last["tool_call_id"]
        if len(observed_tools) < len(sequence):
            name = sequence[len(observed_tools)]
            argument = _PERSON if (turn, name) == (7, "record_person") else f"fixture-{turn}"
            return _response(tool_name=name, argument=argument)
        request_tokens = measured
        reply = "关于刚才这段记录，先对照时间，再按地点区分两件事，然后把不确定的地方单独标出来。"
        if turn % 3:
            reply = f"第{turn}轮。" + reply * (4 + turn % 7) + "后续需要时还可以对照原始记录。"
        return _response(reply)

    tool_names = {name for _, names in cases for name in names}
    tools = [build_tool(name) for name in sorted(tool_names)]
    gateway = LingquGateway(
        env={
            "COMPANY_LLM_API_KEY": "offline-context-fixture",  # allowlist secret: offline provider never uses a key
            "LINGQU_PROFILE_CHAT": "deepseek/deepseek-v4.1-flash",
            "LINGQU_FALLBACK_ENABLED": "0",
        }
    )
    env = {name: value for name, value in os.environ.items() if not name.startswith("AGENT_CONTEXT_")}
    env.update(
        AGENT_HISTORY_COMPACTION_TOKENS="0" if mode == "raw" else "12000" if volume else "1800",
        AGENT_LLM_MAX_TOKENS="2048",
    )
    config = {"configurable": {"thread_id": f"offline-c01-{workload}"}}
    projection = context_compaction._model_history if mode == "active" else list
    with (
        patch.dict(os.environ, env, clear=True),
        patch.dict(sys.modules, {"litellm": SimpleNamespace(completion=completion)}),
        patch.object(context_compaction, "_model_history", projection),
        patch.object(context_compaction, "log_event", capture),
        patch.object(agent_core, "get_memory_saver", return_value=MemorySaver()),
        patch.object(agent_core, "build_model", side_effect=lambda: LingquChatModel(gateway=gateway)),
        patch.object(agent_core, "_TOOL_LIST", return_value=tools),
        patch.object(agent_core, "_AGENT_CACHE", None),
    ):
        graph = agent_core.build_agent()
        for turn, (query, expected_tools) in enumerate(cases, 1):
            observed_tools.clear()
            request_tokens = {}
            state = graph.invoke({"messages": [HumanMessage(content=query)]}, config)
            _require(tuple(observed_tools) == expected_tools, f"Turn {turn}: scripted tool sequence differed")
            _require(request_tokens and state["messages"][-1].text, f"Turn {turn}: request or reply missing")
            if workload == "behavior":
                reports.append(
                    {
                        "turn": turn,
                        "tools": observed_tools.copy(),
                        "writes": {
                            key: side_effects[key] for (number, _), (key, _, _) in _WRITES.items() if number == turn
                        },
                    }
                )
    _require(
        len(state["messages"]) == len(cases) * 2 + 2 * sum(len(names) for _, names in cases),
        "Checkpoint message count differed",
    )
    if not volume:
        page = resolve_fetched_page(state["messages"], fetch_id)
        _require(page and page["text_content"] == _WEB_TEXT, "Full page did not survive in the checkpoint")
        _require(
            side_effects["overtime"] == "十一点，很累" and side_effects["emotion"] is None,
            "Correction or soft-delete fixture state differed",
        )
        _require(
            side_effects["person_order"] == "老三" and side_effects["collection"] is None,
            "Person update or collection deletion fixture state differed",
        )
    return {
        "mode": mode,
        "workload": workload,
        "source": str(Path(context_compaction.__file__).resolve()),
        "model_profile": "deepseek/deepseek-v4.1-flash",
        "history_budget": int(env["AGENT_HISTORY_COMPACTION_TOKENS"]),
        "turns": len(cases),
        "last_answer_request": request_tokens,
        "chat_input_total": chat_input_total,
        "summary_input_total": summary_input_total,
        "summary_calls": summary_calls,
        "layers": dict(layers),
        "tool_calls": sum(len(names) for _, names in cases),
        "raw_tool_messages": sum(isinstance(message, ToolMessage) for message in state["messages"]),
        "behavior_cases": reports,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=("volume", "behavior"))
    parser.add_argument("--mode", choices=("active", "raw"), default="active")
    args = parser.parse_args()
    if args.workload == "behavior" and args.mode == "raw":
        parser.error("Raw projection is only a volume reference")
    logging.disable(logging.CRITICAL)
    print(json.dumps(replay(args.workload, args.mode), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
