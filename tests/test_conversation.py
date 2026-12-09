import json
import unittest

from conversation import build_query, record_answer, start_conversation
from history import ROOT
from triage import retrieve


def question(field, number):
    return {"id": f"q{number}", "field": field, "text": f"Please clarify {field}.", "reason": "Compare symptoms."}


class ConversationTest(unittest.TestCase):
    def setUp(self):
        queries = json.loads((ROOT / "eval/dev_queries.json").read_text(encoding="utf-8"))
        self.feedback = next(row for row in queries if row["issue_number"] == 293585)

    def test_new_conversations_keep_independent_feedback_and_steps(self):
        first = start_conversation(self.feedback)
        second = start_conversation(self.feedback)
        first["facts"]["repro_steps"].append("Changed later")

        self.assertNotEqual(first["thread_id"], second["thread_id"])
        self.assertEqual(first["original_feedback"], self.feedback)
        self.assertEqual(second["facts"]["repro_steps"], self.feedback["repro_steps"])
        self.assertEqual(first["round"], 0)
        self.assertEqual(first["status"], "reviewing")

    def test_correction_replaces_query_fact_and_preserves_both_answers(self):
        state = start_conversation(self.feedback)
        first = record_answer(state, [question("input_visible", 1)], "Visible.", {
            "input_visible": True, "symptom_summary": "Terminal prints duplicated text.",
        })
        second = record_answer(first, [question("input_visible", 2)], "Correction: invisible.", {
            "input_visible": False, "symptom_summary": "Terminal hides typed characters.",
        })

        self.assertTrue(first["facts"]["input_visible"])
        self.assertFalse(second["facts"]["input_visible"])
        self.assertEqual(second["original_feedback"], self.feedback)
        self.assertEqual([turn["answer"] for turn in second["turns"]], ["Visible.", "Correction: invisible."])
        history = [item for item in second["fact_history"] if item["field"] == "input_visible"]
        self.assertEqual([(item["value"], item["source_round"]) for item in history], [(True, 1), (False, 2)])
        query = build_query(second)
        self.assertIn("Terminal hides typed characters.", query["symptom_summary"])
        self.assertNotIn("duplicated", query["title"] + query["symptom_summary"])
        self.assertIn("invisible", query["symptom_summary"])

    def test_unknown_answer_stays_unresolved_then_false_resolves_the_field(self):
        state = start_conversation(self.feedback)
        unknown = record_answer(state, [question("input_visible", 1)], "I do not know.", {"input_visible": None})

        self.assertIn("q1", unknown["answered_question_ids"])
        self.assertIn("input_visible", unknown["unresolved_fields"])
        self.assertIsNone(unknown["facts"]["input_visible"])
        self.assertNotIn("Typed characters", build_query(unknown)["symptom_summary"])

        known = record_answer(unknown, [question("input_visible", 2)], "They are invisible.", {"input_visible": False})
        self.assertNotIn("input_visible", known["unresolved_fields"])
        self.assertIn("invisible", build_query(known)["symptom_summary"])

    def test_answer_updates_multiple_fields_and_clears_previous_suggestion(self):
        state = start_conversation(self.feedback)
        state.update(status="ready_for_review", handoff_draft="Old handoff")
        state["decision"] = {"action": "create_new", "linked_issue_number": None, "evidence": [], "questions": []}
        state["matches"] = [{"ticket": self.feedback, "score": 0.5}]
        steps = ["Open PowerShell", "Type dir"]
        updated = record_answer(state, [question("shell", 1)], "PowerShell; open it and type dir.", {
            "shell": "PowerShell", "repro_steps": steps,
        })
        steps.append("Unrelated edit")

        self.assertEqual(updated["round"], 1)
        self.assertEqual(updated["facts"]["shell"], "PowerShell")
        self.assertEqual(updated["facts"]["repro_steps"], ["Open PowerShell", "Type dir"])
        self.assertEqual(updated["status"], "reviewing")
        self.assertIsNone(updated["decision"])
        self.assertEqual(updated["matches"], [])
        self.assertEqual(updated["handoff_draft"], "")
        self.assertEqual(state["handoff_draft"], "Old handoff")

    def test_retrieval_uses_new_facts_and_original_cutoff(self):
        state = start_conversation(self.feedback)
        state = record_answer(state, [question("trigger", 1)], "NeonPaste clears output.", {
            "symptom_summary": "NeonPaste clears terminal output.",
            "trigger": "NeonPaste Insert Marker", "repro_steps": ["Run echo READY", "Insert Marker"],
        })
        query = build_query(state)
        earlier = dict(self.feedback, issue_number=100, created_at="2026-02-06T00:00:00Z",
                       title="NeonPaste", symptom_summary="NeonPaste clears terminal output.")
        later = dict(earlier, issue_number=200, created_at="2026-02-08T00:00:00Z")
        matches = retrieve(query, [earlier, later])

        self.assertEqual(query["created_at"], self.feedback["created_at"])
        self.assertIn("NeonPaste Insert Marker", query["symptom_summary"])
        self.assertIn("Run echo READY", query["symptom_summary"])
        self.assertEqual([ticket["issue_number"] for ticket, _ in matches], [100])

    def test_new_retrieval_input_can_change_the_leading_candidate(self):
        state = start_conversation(self.feedback)
        state["facts"].update(symptom_summary="Alpha blinks", repro_steps=[], os_version=None, vscode_version=None)
        history = [
            dict(self.feedback, issue_number=100, created_at="2026-02-06T00:00:00Z", title="Alpha", symptom_summary="Alpha blinks"),
            dict(self.feedback, issue_number=200, created_at="2026-02-06T00:00:00Z", title="Beta", symptom_summary="Beta duplicates"),
        ]
        first = retrieve(build_query(state), history)
        updated = record_answer(state, [question("symptom_summary", 1)], "Correction: Beta duplicates.", {
            "symptom_summary": "Beta duplicates",
        })
        second = retrieve(build_query(updated), history)

        self.assertEqual(first[0][0]["issue_number"], 100)
        self.assertEqual(second[0][0]["issue_number"], 200)

    def test_partial_answer_retains_other_pending_fields(self):
        state = start_conversation(self.feedback)
        state["unresolved_fields"] = ["vscode_version"]
        updated = record_answer(state, [question("shell", 1), question("error_message", 2)],
                                "I use PowerShell.", {"shell": "PowerShell"})

        self.assertEqual(updated["answered_question_ids"], ["q1"])
        self.assertEqual(updated["unresolved_fields"], ["vscode_version", "error_message"])
