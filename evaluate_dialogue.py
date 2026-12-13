"""Replay the multi-turn holdout with scripted responses or Gemini."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter, sleep
from urllib.error import HTTPError

from langgraph.types import Command

from conversation import start_conversation
from evaluate import load_json
from model_review import EvidenceError, extract_facts, review_dialogue
from triage import baseline_action
from workflow import build_graph


def answer_for(questions, facts, original):
    """Reveal only facts requested in this turn, including explicit corrections."""
    updates = {q["field"]: facts.get(q["field"]) for q in questions}
    lines = []
    for field, value in updates.items():
        label = field.replace("_", " ")
        if value is None:
            lines.append(f"I cannot check {label} at the moment.")
        elif isinstance(value, list):
            lines.append(" ".join(value))
        elif original.get(field) and original[field] != value:
            lines.append(f"Correction: the affected machine's {label} is {value}.")
        else:
            lines.append(f"{label}: {value}")
    return "\n".join(lines), updates


def scripted_review(state):
    """Exercise two interrupts and real retrieval without calling Gemini."""
    steps = state["facts"]["repro_steps"]
    if not steps:
        field = "os_version" if not state["round"] else "repro_steps"
        question = "Which OS build is affected?" if field == "os_version" else "What steps reproduce this?"
        return {"action": "request_info", "linked_issue_number": None, "evidence": [],
                "questions": [{"id": f"q{state['round']}", "field": field, "text": question,
                               "reason": "Check the environment and specific trigger."}]}
    matches = [(m["ticket"], m["score"]) for m in state["matches"]]
    _, link = baseline_action(state["facts"], matches)
    return {"action": "link_existing" if link else "create_new", "questions": [], "evidence": [],
            "linked_issue_number": link}


def paced_call(interval):
    """Space all online requests, including extraction and the next case."""
    next_start = 0

    def request(calls, function, *args):
        nonlocal next_start
        for attempt in range(2):
            delay = next_start - perf_counter()
            if delay > 0:
                sleep(delay)
            start = perf_counter()
            next_start = start + interval
            entry = {"stage": function.__name__}
            calls.append(entry)
            try:
                entry["model"], result = function(*args)
                return result
            except EvidenceError as exc:
                entry["error"] = str(exc)
                if attempt:
                    raise
                print("Invalid evidence. Retrying this review once.", flush=True)
            except RuntimeError as exc:
                response = exc.__cause__
                if not isinstance(response, HTTPError) or response.code not in (429, 503):
                    raise
                entry["http_status"] = response.code
                if attempt:
                    raise
                hint = (response.headers or {}).get("Retry-After", "")
                wait = max(interval, int(hint) if hint.isdigit() else (60 if response.code == 429 else 10))
                print(f"HTTP {response.code}. Retrying this step once in {wait:g}s.", flush=True)
                next_start = perf_counter() + wait
            finally:
                entry["seconds"] = round(perf_counter() - start, 3)

    return request


def replay(case, candidates, online, request=None):
    state = start_conversation(case["feedback"])
    config = {"configurable": {"thread_id": state["thread_id"]}}
    calls, turns = [], []
    started = perf_counter()

    request = request or paced_call(0)
    graph = build_graph(candidates, lambda s: request(calls, review_dialogue, s) if online else scripted_review(s),
                        extractor=(lambda *args: request(calls, extract_facts, *args)) if online else None)
    command = state
    known = dict(case["feedback"])
    stalled = 0
    error = None
    try:
        while True:
            state = graph.invoke(command, config)
            decision = state["decision"]
            turns.append({**decision, "round": state["round"], "status": state["status"], "facts": state["facts"],
                          "candidates": [{"issue": m["ticket"]["issue_number"], "score": m["score"]}
                                         for m in state["matches"]]})
            if "__interrupt__" not in state or state["round"] >= 5 or stalled == 2:
                break
            answer, updates = answer_for(decision["questions"], case["answers"], case["feedback"])
            turns[-1].update(answer=answer, supplied=updates)
            stalled = 0 if any(v is not None and v != known.get(k) for k, v in updates.items()) else stalled + 1
            known.update(updates)
            command = Command(resume={"answer": answer, "updates": updates} if not online else {"answer": answer})
    except (RuntimeError, ValueError) as exc:
        error = str(exc)
    return {"scenario_id": case["scenario_id"], "feedback": case["feedback"], "turns": turns,
            "calls": calls, "seconds": round(perf_counter() - started, 3), "error": error}


def score(row, expected):
    turns = row["turns"]
    target = expected["action"]

    def matches(turn):
        return (turn["action"] == target and turn["linked_issue_number"] == expected["linked_issue_number"]
                and turn["status"] == expected["statuses"][-1])

    last = turns[-1] if turns else {}
    action = last.get("action")
    supplied = {k for turn in turns[:-1] for k, v in turn["supplied"].items() if v is not None}
    detail = any(last["facts"][field] for field in supplied & {"trigger", "repro_steps", "error_message"})
    corrected = not expected.get("corrected_os") or last.get("facts", {}).get("os_version") == expected["corrected_os"]
    if target == "create_new":
        detail = detail and bool(last.get("facts", {}).get("os_version"))
    adequate = last.get("round", 0) >= 2 if target == "request_info" else detail and corrected
    return {"expected": expected, "initial_correct": bool(turns and matches(turns[0])),
            "correct": bool(not row["error"] and turns and matches(last) and adequate),
            "false_link": action == "link_existing" and last["linked_issue_number"] != expected["linked_issue_number"],
            "premature_new": action == "create_new" and (target != "create_new" or not detail)}


def summarize(rows):
    terminal = [r for r in rows if r["expected"]["action"] != "request_info"]
    waiting = [r for r in rows if r["expected"]["action"] == "request_info"]
    rounds = [r["turns"][-1]["round"] for r in rows if r["turns"] and not r["error"]
              and r["turns"][-1]["status"] == "ready_for_review"]
    return {"cases": len(rows), "errors": sum(bool(r["error"]) for r in rows),
            "initial_correct": sum(r["initial_correct"] for r in rows),
            "final_correct": sum(r["correct"] for r in rows),
            "terminal_correct": sum(r["correct"] for r in terminal),
            "waiting_correct": sum(r["correct"] for r in waiting),
            "false_links": sum(r["false_link"] for r in rows),
            "false_links_on_new": sum(r["false_link"] for r in rows if r["expected"]["action"] == "create_new"),
            "premature_new": sum(r["premature_new"] for r in rows),
            "median_terminal_rounds": median(rounds) if rounds else None,
            "model_calls": sum(r.get("prior_calls", 0) + len(r["calls"]) for r in rows),
            "seconds": round(sum(r.get("prior_seconds", 0) + r["seconds"] for r in rows), 3)}


def save_report(path, report):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true", help="run real Gemini calls")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--resume", action="store_true", help="keep completed Gemini cases in the output file")
    parser.add_argument("--rerun", nargs="+", default=[], metavar="ID", help="also retest selected completed cases")
    parser.add_argument("--interval", type=float, default=6, help="minimum seconds between online requests")
    args = parser.parse_args()
    if args.online and not os.getenv("GEMINI_API_KEY"):
        parser.error("set GEMINI_API_KEY before running --online")
    mode = "gemini" if args.online else "scripted"
    output = args.output or Path(f"runs/dialogue-{mode}.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    cases = load_json("eval/dialogue_holdout_queries.json")["scenarios"]
    candidates = load_json("data/seed_issues.json")
    report = {"mode": mode, "cases": []}
    if args.rerun and not args.resume:
        parser.error("--rerun requires --resume")
    if args.resume:
        if not args.online or not output.is_file():
            parser.error("--resume needs --online and an existing report at " + str(output))
        report = json.loads(output.read_text(encoding="utf-8"))
        inputs = {case["scenario_id"]: case["feedback"] for case in cases}
        if set(args.rerun) - inputs.keys():
            parser.error("unknown scenario ID in --rerun")
        if report["mode"] != "gemini" or any(inputs.get(r["scenario_id"]) != r["feedback"] for r in report["cases"]):
            parser.error("the report must use the same Gemini holdout")

    saved = {r["scenario_id"]: r for r in report["cases"]}
    request = paced_call(args.interval)
    for index, case in enumerate(cases, 1):
        name = case["scenario_id"]
        if name in saved and not saved[name]["error"] and name not in args.rerun:
            print(f"Keeping {name}")
            continue
        print(f"{mode} {name} ({index}/{len(cases)})", flush=True)
        row = replay(case, candidates, args.online, request)
        if name in saved:
            previous = saved[name]
            if not previous["error"]:
                row["previous_result"] = {"action": previous["turns"][-1]["action"], "correct": previous.get("correct")}
            elif "previous_result" in previous:
                row["previous_result"] = previous["previous_result"]
            row["prior_calls"] = previous.get("prior_calls", 0) + len(previous["calls"])
            row["prior_seconds"] = previous.get("prior_seconds", 0) + previous["seconds"]
        saved[name] = row
        if row["error"]:
            print(row["error"])
        if args.online:
            save_report(output, {"mode": mode, "cases": list(saved.values())})
            if row["calls"] and row["calls"][-1].get("http_status") in (429, 503):
                print(f"Paused at {name}. Progress saved to {output}. Run again with --resume.")
                return 2

    rows = [saved[case["scenario_id"]] for case in cases]
    expected = load_json("eval/dialogue_holdout_expected.json")
    for row in rows:
        row.update(score(row, expected[row["scenario_id"]]))
    summary = summarize(rows)
    passed = (len(rows) == 12 and not summary["errors"] and summary["terminal_correct"] >= 7
              and summary["waiting_correct"] == 4 and not summary["false_links_on_new"])
    report = {"mode": mode, "summary": summary, "online_numeric_gate": passed if args.online else None, "cases": rows}
    save_report(output, report)
    print(json.dumps(summary, indent=2))
    print("Report:", output)
    if args.online:
        print("Online numeric gate:", "PASS" if passed else "FAIL")
        return 0 if passed else 1
    return 0 if summary["final_correct"] == 12 else 1


if __name__ == "__main__":
    raise SystemExit(main())
