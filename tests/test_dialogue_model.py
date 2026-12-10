import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from langgraph.types import Command

from conversation import build_query, record_answer, start_conversation
from dialogue import main
from history import ROOT
from model_review import extract_facts, link_questions, review_dialogue
from triage import retrieve
from workflow import build_graph


def question(field="input_visible"):
    return {"action": "request_info", "linked_issue_number": None,
            "evidence": [{"issue_number": 293585, "observation": "A distinguishing fact is missing."}],
            "questions": [{"field": field, "text": f"Please clarify {field}.", "reason": "Distinguish symptoms."}]}


def linked():
    return {"action": "link_existing", "linked_issue_number": 288707,
            "evidence": [{"issue_number": 288707, "observation": "Typed characters are invisible."}],
            "questions": []}


class DialogueModelTest(unittest.TestCase):
    def setUp(self):
        rows = json.loads((ROOT / "eval/dev_queries.json").read_text(encoding="utf-8"))
        feedback = next(row for row in rows if row["issue_number"] == 293585)
        self.state = start_conversation(feedback, "online-test")
        self.candidates = json.loads((ROOT / "data/seed_issues.json").read_text(encoding="utf-8"))
        self.config = {"configurable": {"thread_id": "online-test"}}

    def graph(self):
        return build_graph(self.candidates, lambda state: review_dialogue(state)[1],
                           extractor=lambda *args: extract_facts(*args)[1])

    def test_extraction_keeps_false_unknown_and_explicit_corrections(self):
        self.state["facts"]["input_visible"] = True
        for updates in ({"input_visible": False, "symptom_summary": "Typed characters are invisible."},
                        {"input_visible": None}, {}):
            with self.subTest(updates=updates), patch("model_review.generate_json", return_value=("test", updates)) as call:
                _, result = extract_facts(self.state, [], "Correction: check the affected computer.")
                self.assertEqual(result, updates)
                self.assertEqual(call.call_args.args[1]["facts"]["input_visible"], True)
                self.assertEqual(self.state["facts"]["input_visible"], True)

    def test_extraction_checks_field_types(self):
        for updates in ({"input_visible": "false"}, {"repro_steps": [3]}, {"unexpected": True}):
            with self.subTest(updates=updates), patch("model_review.generate_json", return_value=("test", updates)):
                with self.assertRaises(ValueError):
                    extract_facts(self.state, [], "Some answer")

    def test_review_receives_latest_facts_history_and_only_current_candidates(self):
        asked = [dict(question()["questions"][0], id="q1")]
        state = record_answer(self.state, asked, "The characters are invisible.", {"input_visible": False})
        state["matches"] = [{"ticket": ticket, "score": score}
                            for ticket, score in retrieve(build_query(state), self.candidates)]
        with patch("model_review.generate_json", return_value=("test", question("trigger"))) as call:
            _, decision = review_dialogue(state)
        context = call.call_args.args[1]
        self.assertFalse(context["facts"]["input_visible"])
        self.assertEqual(context["turns"][0]["answer"], "The characters are invisible.")
        self.assertEqual(context["answered_question_ids"], ["q1"])
        self.assertEqual(context["fact_history"][-1]["source_round"], 1)
        self.assertEqual(len(context["candidates"]), 3)
        comparisons = {row["issue_number"]: row["differences"] for row in context["environment_comparison"]}
        self.assertEqual(comparisons[288707]["vscode_version"], {"current": "1.79.2", "candidate": "1.108.1"})
        self.assertEqual(comparisons[288707]["os_version"], {"current": "Windows x64 6.2.9200", "candidate": "Windows x64 6.0.6001"})
        self.assertEqual(comparisons[285493], {})
        self.assertTrue(all("source_url" not in row for row in context["candidates"]))
        self.assertNotIn("answer_cards", json.dumps(context))
        self.assertNotIn("expected_action", json.dumps(context))
        self.assertEqual(decision["questions"][0]["id"], "r2-1-trigger")
        self.assertEqual(decision["evidence"][0]["source_url"], self.state["original_feedback"]["source_url"])

    def test_two_natural_language_answers_reach_link_suggestion(self):
        responses = [question(), {"input_visible": False}, question("trigger"),
                     {"trigger": "Typing in a fresh terminal", "repro_steps": ["Open terminal", "Type dir"],
                      "os_version": "Windows x64 6.0.6001", "vscode_version": "1.108.1"}, linked()]
        with patch("model_review.generate_json", side_effect=[("test", value) for value in responses]) as call:
            graph = self.graph()
            graph.invoke(self.state, self.config)
            graph.invoke(Command(resume={"answer": "No, the characters are invisible."}), self.config)
            final = graph.invoke(Command(resume={"answer": "Windows x64 6.0.6001, VS Code 1.108.1; open a fresh terminal, then type dir."}), self.config)
        self.assertEqual(final["round"], 2)
        self.assertEqual(len(final["turns"]), 2)
        self.assertEqual(final["status"], "ready_for_review")
        self.assertIn("https://github.com/microsoft/vscode/issues/288707", final["handoff_draft"])
        self.assertEqual(call.call_count, 5)

    def test_premature_model_link_waits_for_environment_then_can_finish(self):
        responses = [question(), {"input_visible": False}, linked(),
                     {"os_version": "Windows x64 6.0.6001", "vscode_version": "1.108.1",
                      "trigger": "Fresh installation; external Command Prompt accepts input"}, linked()]
        with patch("model_review.generate_json", side_effect=[("test", value) for value in responses]) as call:
            graph = self.graph()
            graph.invoke(self.state, self.config)
            waiting = graph.invoke(Command(resume={"answer": "Typed characters are invisible; only the cursor blinks."}), self.config)
            self.assertEqual(waiting["decision"]["action"], "request_info")
            self.assertEqual(waiting["status"], "waiting_for_info")
            self.assertIsNone(waiting["decision"]["linked_issue_number"])
            self.assertEqual([q["field"] for q in waiting["decision"]["questions"]], ["os_version", "vscode_version"])
            self.assertEqual(waiting["handoff_draft"], "")
            final = graph.invoke(Command(resume={"answer": "Correct versions: Windows x64 6.0.6001, VS Code 1.108.1; fresh install, external Command Prompt works."}), self.config)
        self.assertEqual(final["status"], "ready_for_review")
        self.assertEqual(final["decision"]["linked_issue_number"], 288707)
        self.assertEqual(final["round"], 2)
        self.assertEqual(call.call_count, 5)

    def test_unknown_environment_still_waits_when_model_attempts_link(self):
        responses = [question(), {"input_visible": False}, linked(),
                     {"os_version": None, "vscode_version": None}, linked()]
        with patch("model_review.generate_json", side_effect=[("test", value) for value in responses]):
            graph = self.graph()
            graph.invoke(self.state, self.config)
            graph.invoke(Command(resume={"answer": "The characters are invisible."}), self.config)
            result = graph.invoke(Command(resume={"answer": "I cannot check either version yet."}), self.config)
        self.assertEqual(result["status"], "waiting_for_info")
        self.assertEqual([q["field"] for q in result["decision"]["questions"]], ["os_version", "vscode_version"])
        self.assertEqual(result["handoff_draft"], "")

    def test_confirmed_cross_version_facts_remain_available_for_model_judgment(self):
        state = record_answer(self.state, [], "Both recorded versions are correct.", {
            "os_version": "Windows x64 6.2.9200", "vscode_version": "1.79.2",
        })
        target = next(ticket for ticket in self.candidates if ticket["issue_number"] == 288707)
        self.assertEqual(link_questions(state, target), [])

    def test_matching_initial_environment_can_finish_in_round_zero(self):
        target = next(ticket for ticket in self.candidates if ticket["issue_number"] == 288707)
        feedback = dict(self.state["original_feedback"], os_version=target["os_version"], vscode_version=target["vscode_version"])
        state = start_conversation(feedback, "online-test")
        state["facts"]["input_visible"] = False
        with patch("model_review.generate_json", return_value=("test", linked())):
            result = self.graph().invoke(state, self.config)
        self.assertEqual(result["round"], 0)
        self.assertEqual(result["status"], "ready_for_review")

    def test_premature_new_suggestion_waits_through_unknown_then_links(self):
        premature = {"action": "create_new", "linked_issue_number": None,
                     "evidence": [{"issue_number": 288707,
                                   "observation": "Candidate has invisible input but a different VS Code version."}],
                     "questions": []}
        responses = [question(), {"input_visible": False}, premature,
                     {"os_version": None, "vscode_version": None}, premature,
                     {"os_version": "Windows x64 6.0.6001", "vscode_version": "1.108.1",
                      "trigger": "Fresh installation; external Command Prompt works"}, linked()]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]):
            graph = self.graph()
            graph.invoke(self.state, self.config)
            waiting = graph.invoke(Command(resume={"answer": "Typed characters are invisible."}), self.config)
            self.assertEqual(waiting["status"], "waiting_for_info")
            self.assertEqual(waiting["decision"]["action"], "request_info")
            self.assertEqual([q["field"] for q in waiting["decision"]["questions"]], ["os_version", "vscode_version"])
            unknown = graph.invoke(Command(resume={"answer": "I cannot check either version."}), self.config)
            self.assertEqual(unknown["status"], "waiting_for_info")
            self.assertEqual(unknown["handoff_draft"], "")
            final = graph.invoke(Command(resume={"answer": "Corrected environment and fresh-install reproduction confirmed."}), self.config)
        self.assertEqual(final["decision"]["linked_issue_number"], 288707)
        self.assertEqual(final["status"], "ready_for_review")

    def test_new_suggestion_still_needs_specific_behavior_when_environment_matches(self):
        target = next(ticket for ticket in self.candidates if ticket["issue_number"] == 288707)
        feedback = dict(target, issue_number=293585, created_at=self.state["original_feedback"]["created_at"])
        state = start_conversation(feedback, "online-test")
        state["facts"]["input_visible"] = False
        new = {"action": "create_new", "linked_issue_number": None,
               "evidence": [{"issue_number": 293585, "observation": "Reported invisible characters."}], "questions": []}
        with patch("model_review.generate_json", return_value=("test", new)):
            result = self.graph().invoke(state, self.config)
        self.assertEqual(result["status"], "waiting_for_info")
        self.assertEqual(result["decision"]["questions"][0]["field"], "trigger")

    def test_new_suggestion_with_trigger_still_confirms_environment(self):
        state = record_answer(self.state, [], "Typing hides the input.", {
            "input_visible": False, "trigger": "Typing in the integrated terminal",
        })
        new = {"action": "create_new", "linked_issue_number": None,
               "evidence": [{"issue_number": 288707, "observation": "Similar symptom with a version difference."}],
               "questions": []}
        with patch("model_review.generate_json", return_value=("test", new)):
            result = self.graph().invoke(state, self.config)
        self.assertEqual(result["status"], "waiting_for_info")
        self.assertEqual([q["field"] for q in result["decision"]["questions"]], ["os_version", "vscode_version"])

    def test_empty_library_actionable_feedback_can_finish_as_new_immediately(self):
        new = {"action": "create_new", "linked_issue_number": None,
               "evidence": [{"issue_number": 293585, "observation": "Reproduction steps supplied."}], "questions": []}
        graph = build_graph([], lambda state: review_dialogue(state)[1])
        with patch("model_review.generate_json", return_value=("test", new)):
            result = graph.invoke(self.state, self.config)
        self.assertEqual(result["round"], 0)
        self.assertEqual(result["decision"]["action"], "create_new")
        self.assertEqual(result["status"], "ready_for_review")

    def test_unknown_answer_remains_waiting(self):
        with patch("model_review.generate_json", side_effect=[("test", question()),
                   ("test", {"input_visible": None}), ("test", question())]):
            graph = self.graph()
            graph.invoke(self.state, self.config)
            result = graph.invoke(Command(resume={"answer": "I cannot check the computer yet."}), self.config)
        self.assertEqual(result["status"], "waiting_for_info")
        self.assertIsNone(result["facts"]["input_visible"])
        self.assertIn("input_visible", result["unresolved_fields"])

    def test_actionable_answer_can_finish_with_new_issue_suggestion(self):
        final = {"action": "create_new", "linked_issue_number": None,
                 "evidence": [{"issue_number": 293585, "observation": "NeonPaste reproducibly clears output."}],
                 "questions": []}
        updates = {"trigger": "NeonPaste: Insert Marker", "shell": "PowerShell",
                   "os_version": "Windows x64 6.2.9200", "vscode_version": "1.79.2",
                   "repro_steps": ["Run echo READY", "Invoke Insert Marker; output clears"]}
        with patch("model_review.generate_json", side_effect=[("test", question("trigger")),
                   ("test", updates), ("test", final)]):
            graph = self.graph()
            graph.invoke(self.state, self.config)
            result = graph.invoke(Command(resume={"answer": "Windows x64 6.2.9200, VS Code 1.79.2; NeonPaste clears PowerShell output after Insert Marker."}), self.config)
        self.assertEqual(result["decision"]["action"], "create_new")
        self.assertEqual(result["status"], "ready_for_review")
        self.assertIn("NeonPaste", result["handoff_draft"])

    def test_extraction_failure_retries_saved_answer_once(self):
        with patch("model_review.generate_json", side_effect=[("test", question()), RuntimeError("temporary failure"),
                   ("test", {"input_visible": False}), ("test", question("trigger"))]):
            graph = self.graph()
            graph.invoke(self.state, self.config)
            with self.assertRaises(RuntimeError):
                graph.invoke(Command(resume={"answer": "The characters are invisible."}), self.config)
            self.assertEqual(graph.get_state(self.config).values["round"], 0)
            result = graph.invoke(None, self.config)
        self.assertEqual(result["round"], 1)
        self.assertEqual(len(result["turns"]), 1)
        self.assertEqual(result["turns"][0]["answer"], "The characters are invisible.")

    def test_review_failure_retries_without_reextracting_answer(self):
        with patch("model_review.generate_json", side_effect=[("test", question()), ("test", {"input_visible": False}),
                   RuntimeError("temporary failure"), ("test", question("trigger"))]) as call:
            graph = self.graph()
            graph.invoke(self.state, self.config)
            with self.assertRaises(RuntimeError):
                graph.invoke(Command(resume={"answer": "No, invisible."}), self.config)
            result = graph.invoke(None, self.config)
        self.assertEqual(result["round"], 1)
        self.assertEqual(len(result["turns"]), 1)
        self.assertEqual(call.call_count, 4)

    def test_invalid_questions_and_citations_are_rejected(self):
        bad = question()
        bad["questions"][0]["field"] = "unsupported"
        unknown_source = question()
        unknown_source["evidence"][0]["issue_number"] = 999999
        for response in (bad, unknown_source, dict(question(), questions=[]), dict(linked(), questions=question()["questions"])):
            with self.subTest(response=response), patch("model_review.generate_json", return_value=("test", response)):
                with self.assertRaises(ValueError):
                    review_dialogue(self.state)

    def test_cli_records_states_and_model_call_timings(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "online.json"
            with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                 patch("sys.argv", ["dialogue.py", "293585", "--output", str(output)]), \
                 patch("model_review.generate_json", return_value=("test", question())), \
                 patch("builtins.input", return_value="/quit"), redirect_stdout(io.StringIO()):
                main()
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["state"]["status"], "waiting_for_info")
        self.assertEqual(report["model_calls"][0]["stage"], "review_dialogue")
        self.assertEqual(report["model_calls"][0]["model"], "test")
        self.assertIn("elapsed_seconds", report["model_calls"][0])
        self.assertEqual(len(report["snapshots"]), 1)
        self.assertNotIn("test-key", json.dumps(report))

    def test_cli_failure_saves_checkpoint_and_returns_failure_status(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "failed.json"
            with patch.dict("os.environ", {"GEMINI_API_KEY": "test-key"}), \
                 patch("sys.argv", ["dialogue.py", "--output", str(output)]), \
                 patch("model_review.generate_json", side_effect=RuntimeError("temporary failure")), \
                 patch("builtins.input", return_value="n"), redirect_stdout(io.StringIO()):
                exit_code = main()
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(exit_code, 1)
        self.assertEqual(report["state"]["round"], 0)
        self.assertEqual(report["model_calls"][0]["error"], "temporary failure")
