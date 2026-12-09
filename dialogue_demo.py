"""Replay manually simulated answers through the multi-turn graph."""

import argparse
import json

from langgraph.types import Command

from conversation import start_conversation
from history import ROOT
from workflow import build_graph


def demo_review(state):
    """Return scripted decisions to demonstrate graph routing with no API calls."""
    facts = state["facts"]
    if facts["input_visible"] is None or facts["trigger"] is None:
        field = "input_visible" if facts["input_visible"] is None else "trigger"
        question = "Can you see the characters you type?" if field == "input_visible" else "What triggers this, and how can it be reproduced?"
        return {
            "action": "request_info", "linked_issue_number": None, "evidence": [],
            "questions": [{"id": f"q{state['round'] + 1}", "field": field,
                           "text": question, "reason": "Clarify the simulated terminal symptoms."}],
        }
    link = facts["input_visible"] is False
    return {
        "action": "link_existing" if link else "create_new",
        "linked_issue_number": 288707 if link else None,
        "evidence": [{"issue_number": state["original_feedback"]["issue_number"],
                      "observation": "Scripted demonstration based on the supplied simulated answers.",
                      "source_url": state["original_feedback"]["source_url"]}],
        "questions": [],
    }


def show(state):
    print(f"round {state['round']}: {state['decision']['action']} / {state['status']}")
    print("candidates:", [match["ticket"]["issue_number"] for match in state["matches"]])
    for question in state["decision"]["questions"]:
        print("question:", question["text"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["link", "new", "unknown", "correction"], nargs="?", default="link")
    args = parser.parse_args()
    scenarios = json.loads((ROOT / "eval/dialogue_dev_queries.json").read_text(encoding="utf-8"))["scenarios"]
    scenario = next(row for row in scenarios if row["scenario_id"] == f"dev-{args.scenario}")
    candidates = json.loads((ROOT / "data/seed_issues.json").read_text(encoding="utf-8"))
    state = start_conversation(scenario["feedback"])
    config = {"configurable": {"thread_id": state["thread_id"]}}
    graph = build_graph(candidates, demo_review)
    print("mode: scripted demonstration (manually simulated answers; no API calls)")
    result = graph.invoke(state, config)
    show(result)
    for card in scenario["answer_cards"]:
        if "__interrupt__" not in result:
            break
        print("answer:", card["answer"])
        result = graph.invoke(Command(resume={"answer": card["answer"], "updates": card["updates"]}), config)
        show(result)
    print(result["handoff_draft"] or "Waiting for further information.")


if __name__ == "__main__":
    main()
