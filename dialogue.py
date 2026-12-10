"""Triage a feedback with Gemini, accepting a natural-language answer each turn."""

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from langgraph.types import Command

from conversation import start_conversation
from dialogue_demo import show
from history import load_replay
from model_review import extract_facts, review_dialogue
from workflow import build_graph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issue_number", type=int, nargs="?", default=293585)
    parser.add_argument("--output", type=Path, help="save states and model call timings as JSON")
    args = parser.parse_args()
    if not os.getenv("GEMINI_API_KEY"):
        parser.error("set GEMINI_API_KEY before starting the Gemini conversation")
    feedback, candidates = load_replay(parser, args.issue_number)
    state = start_conversation(feedback)
    config = {"configurable": {"thread_id": state["thread_id"]}}
    calls, snapshots = [], []

    def call(function, *values):
        started = perf_counter()
        entry = {"stage": function.__name__}
        try:
            model, result = function(*values)
            entry["model"] = model
            return result
        except (RuntimeError, ValueError) as error:
            entry["error"] = str(error)
            raise
        finally:
            entry["elapsed_seconds"] = round(perf_counter() - started, 3)
            calls.append(entry)

    graph = build_graph(candidates, lambda current: call(review_dialogue, current),
                        extractor=lambda *values: call(extract_facts, *values))
    command = state
    output = args.output or Path("runs") / f"dialogue-{state['thread_id']}.json"
    exit_code = 0
    print("mode: Gemini conversation; answer each question, /quit to save and exit")
    try:
        while True:
            try:
                result = graph.invoke(command, config)
            except (RuntimeError, ValueError) as error:
                print(f"error: {error}")
                if input("Retry the saved step? [y/N]: ").strip().lower() != "y":
                    exit_code = 1
                    break
                command = None
                continue
            snapshots.append(graph.get_state(config).values)
            show(result)
            for question in result["decision"]["questions"]:
                print("reason:", question["reason"])
            if "__interrupt__" not in result:
                print(result["handoff_draft"])
                break
            answer = input("answer: ").strip()
            if answer == "/quit":
                break
            command = Command(resume={"answer": answer})
    except (EOFError, KeyboardInterrupt):
        print("\nConversation saved.")
    finally:
        report = {"mode": "gemini", "model_calls": calls, "snapshots": snapshots,
                  "state": graph.get_state(config).values}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Report: {output}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
