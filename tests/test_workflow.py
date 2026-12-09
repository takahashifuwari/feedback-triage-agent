import json
import subprocess
import sys
import unittest
from unittest.mock import Mock

from langgraph.types import Command

from conversation import start_conversation
from history import ROOT
from workflow import build_graph


def ask(field):
    return {"action": "request_info", "linked_issue_number": None, "evidence": [], "questions": [
        {"id": field, "field": field, "text": f"Please clarify {field}.", "reason": "Distinguish symptoms."},
    ]}


def finish(number=None):
    return {"action": "link_existing" if number else "create_new", "linked_issue_number": number,
            "evidence": [], "questions": []}


def resume(graph, config, updates):
    return graph.invoke(Command(resume={"answer": "User supplied facts.", "updates": updates}), config)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        queries = json.loads((ROOT / "eval/dev_queries.json").read_text(encoding="utf-8"))
        self.feedback = next(row for row in queries if row["issue_number"] == 293585)
        self.candidates = json.loads((ROOT / "data/seed_issues.json").read_text(encoding="utf-8"))
        self.state = start_conversation(self.feedback, "first")
        self.config = {"configurable": {"thread_id": "first"}}

    def test_two_pauses_resume_once_per_answer_and_finish_with_a_link(self):
        reviewer = Mock(side_effect=[ask("input_visible"), ask("trigger"), finish(288707)])
        graph = build_graph(self.candidates, reviewer)
        first = graph.invoke(self.state, self.config)
        self.assertEqual(first["status"], "waiting_for_info")
        self.assertEqual(first["round"], 0)
        self.assertIn("__interrupt__", first)
        self.assertEqual(first["__interrupt__"][0].value["questions"][0]["field"], "input_visible")
        graph.get_state(self.config)
        self.assertEqual(reviewer.call_count, 1)

        second = resume(graph, self.config, {"input_visible": False})
        self.assertEqual(second["round"], 1)
        self.assertIn("__interrupt__", second)
        final = resume(graph, self.config, {"trigger": "Typing in a fresh integrated terminal"})
        self.assertEqual(final["decision"]["linked_issue_number"], 288707)
        self.assertEqual(final["status"], "ready_for_review")
        self.assertEqual(len(final["turns"]), 2)
        self.assertEqual([turn["round"] for turn in final["turns"]], [1, 2])
        self.assertEqual(reviewer.call_count, 3)
        self.assertIn("https://github.com/microsoft/vscode/issues/288707", final["handoff_draft"])
        self.assertEqual(graph.get_state(self.config).next, ())

    def test_unknown_answers_keep_waiting_across_multiple_resumes(self):
        reviewer = Mock(side_effect=lambda state: ask("input_visible"))
        graph = build_graph(self.candidates, reviewer)
        graph.invoke(self.state, self.config)
        for round_number in range(1, 5):
            state = resume(graph, self.config, {"input_visible": None})
            self.assertEqual(state["round"], round_number)
            self.assertEqual(state["status"], "waiting_for_info")
            self.assertIn("__interrupt__", state)
            self.assertIsNone(state["facts"]["input_visible"])
            self.assertEqual(state["handoff_draft"], "")
        self.assertEqual(reviewer.call_count, 5)

    def test_actionable_feedback_with_empty_library_can_finish_as_new(self):
        graph = build_graph([], Mock(side_effect=[ask("trigger"), finish()]))
        graph.invoke(self.state, self.config)
        result = resume(graph, self.config, {"trigger": "NeonPaste clears output", "repro_steps": ["Run Insert Marker"]})
        self.assertEqual(result["decision"]["action"], "create_new")
        self.assertEqual(result["status"], "ready_for_review")
        self.assertEqual(result["matches"], [])
        self.assertIn("NeonPaste", result["handoff_draft"])
        self.assertIn("Current library: no credible matching earlier issue found.", result["handoff_draft"])

    def test_correction_retrieves_a_different_candidate_with_original_cutoff(self):
        feedback = dict(self.feedback, title="Alpha", symptom_summary="Alpha blinks", repro_steps=[],
                        os_version=None, vscode_version=None)
        history = [dict(feedback, issue_number=100, created_at="2026-02-06T00:00:00Z"),
                   dict(feedback, issue_number=200, title="Beta", symptom_summary="Beta duplicates",
                        created_at="2026-02-06T00:00:00Z"),
                   dict(feedback, issue_number=300, title="Beta", symptom_summary="Beta duplicates",
                        created_at="2026-02-08T00:00:00Z")]
        graph = build_graph(history, lambda state: ask("symptom_summary") if state["round"] < 2
                            else finish(state["matches"][0]["ticket"]["issue_number"]))
        initial = graph.invoke(start_conversation(feedback, "first"), self.config)
        self.assertEqual(initial["matches"][0]["ticket"]["issue_number"], 100)
        corrected = resume(graph, self.config, {"symptom_summary": "Beta duplicates"})
        self.assertEqual(corrected["matches"][0]["ticket"]["issue_number"], 200)
        final = resume(graph, self.config, {"symptom_summary": "Beta duplicates repeatedly"})
        self.assertEqual(final["decision"]["linked_issue_number"], 200)
        self.assertNotIn(300, [match["ticket"]["issue_number"] for match in final["matches"]])
        self.assertEqual(final["original_feedback"], feedback)

    def test_threads_keep_their_own_answers(self):
        graph = build_graph(self.candidates, lambda state: ask("trigger") if state["round"] else ask("input_visible"))
        other = {"configurable": {"thread_id": "second"}}
        graph.invoke(self.state, self.config)
        graph.invoke(start_conversation(self.feedback, "second"), other)
        resume(graph, self.config, {"input_visible": False})
        self.assertEqual(graph.get_state(self.config).values["round"], 1)
        self.assertEqual(graph.get_state(other).values["round"], 0)
        self.assertIsNone(graph.get_state(other).values["facts"]["input_visible"])

    def test_link_target_is_validated_against_current_candidates(self):
        graph = build_graph(self.candidates, lambda state: finish(999999))
        with self.assertRaisesRegex(ValueError, "among the retrieved candidates"):
            graph.invoke(self.state, self.config)

    def test_cli_replays_the_four_development_paths(self):
        for name, action in [("link", "link_existing"), ("new", "create_new"),
                             ("unknown", "request_info"), ("correction", "link_existing")]:
            with self.subTest(name=name):
                output = subprocess.check_output([sys.executable, str(ROOT / "dialogue_demo.py"), name], text=True)
                expected_status = "waiting_for_info" if name == "unknown" else "ready_for_review"
                self.assertIn(f"{action} / {expected_status}", output)
                self.assertIn("no API calls", output)
