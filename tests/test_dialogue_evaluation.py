import unittest
from collections import Counter
from unittest.mock import patch

from evaluate import load_json
from evaluate_dialogue import replay, score, summarize


def decision(field=None, link=None):
    return {"action": "request_info" if field else "link_existing" if link else "create_new",
            "linked_issue_number": link,
            "evidence": [{"issue_number": 0, "observation": "Observed on this machine."}],
            "questions": [{"field": field, "text": "Please clarify " + field, "reason": "Compare symptoms."}]
                         if field else []}


class DialogueEvaluationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.candidates = load_json("data/seed_issues.json")
        cls.cases = {c["scenario_id"]: c for c in load_json("eval/dialogue_holdout_queries.json")["scenarios"]}
        cls.expected = load_json("eval/dialogue_holdout_expected.json")

    def test_scripted_paths_follow_frozen_rounds_and_rerank(self):
        self.assertEqual(self.cases.keys(), self.expected.keys())
        self.assertEqual(Counter(x["action"] for x in self.expected.values()),
                         {"link_existing": 4, "create_new": 4, "request_info": 4})
        rows = {}
        for name, case in self.cases.items():
            with self.subTest(name=name):
                row = replay(case, self.candidates, online=False)
                rows[name] = row
                row.update(score(row, self.expected[name]))
                self.assertEqual([t["status"] for t in row["turns"]], self.expected[name]["statuses"])
                self.assertTrue(row["correct"])
        change = rows["T07"]["turns"]
        self.assertNotEqual(change[0]["candidates"][0]["issue"], change[-1]["linked_issue_number"])
        self.assertEqual(rows["T01"]["turns"][1]["facts"]["os_version"], "Windows x64 10.0.22631")
        self.assertEqual(summarize(rows.values())["model_calls"], 0)

    def test_gemini_gets_only_requested_answers_and_no_grading_data(self):
        case = self.cases["T01"]
        facts = case["answers"]
        responses = [decision("os_version"), {"os_version": facts["os_version"]}, decision("repro_steps"),
                     {"repro_steps": facts["repro_steps"]}, decision(link=227137)]
        with patch("model_review.generate_json", side_effect=[("test", r) for r in responses]) as model:
            row = replay(case, self.candidates, online=True)
        self.assertTrue(score(row, self.expected["T01"])["correct"])
        self.assertEqual(len(row["calls"]), 5)
        self.assertIn("Correction", model.call_args_list[1].args[1]["answer"])
        self.assertNotIn(facts["repro_steps"][0], model.call_args_list[1].args[1]["answer"])
        for call in model.call_args_list:
            context = call.args[1]
            self.assertFalse({"expected", "scenario_id", "answers", "rationale"} & context.keys())

    def test_api_failure_does_not_count_as_a_valid_wait_or_abort_scoring(self):
        for name in ("T01", "T03"):
            with patch("model_review.generate_json", side_effect=RuntimeError("API unavailable")):
                row = replay(self.cases[name], self.candidates, online=True)
            self.assertFalse(score(row, self.expected[name])["correct"])
            self.assertEqual(row["error"], "API unavailable")
            self.assertEqual(len(row["calls"]), 1)

    def test_early_new_and_wrong_links_do_not_pass(self):
        row = replay(self.cases["T02"], self.candidates, online=False)
        row["turns"] = row["turns"][:1]
        row["turns"][0].update(action="create_new", status="ready_for_review")
        result = score(row, self.expected["T02"])
        self.assertTrue(result["premature_new"])
        self.assertFalse(result["correct"])
        row["turns"][0].update(action="link_existing", linked_issue_number=293305)
        self.assertTrue(score(row, self.expected["T02"])["false_link"])

    def test_repeated_unknown_stops_replay_with_open_questions(self):
        with patch("model_review.generate_json", side_effect=[
            ("test", decision("trigger")), ("test", {"trigger": None}), ("test", decision("trigger")),
            ("test", {"trigger": None}), ("test", decision("trigger")),
        ]):
            row = replay(self.cases["T03"], self.candidates, online=True)
        self.assertEqual(row["turns"][-1]["round"], 2)
        self.assertTrue(row["turns"][-1]["questions"])
        self.assertTrue(score(row, self.expected["T03"])["correct"])
