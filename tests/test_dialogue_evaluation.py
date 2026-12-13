import json
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from evaluate import load_json
from evaluate_dialogue import main, paced_call, replay, score, summarize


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

    @patch("evaluate_dialogue.sleep")
    def test_rate_limit_retries_only_failed_extraction(self, sleep):
        error = RuntimeError("Gemini API returned HTTP 429")
        error.__cause__ = HTTPError("", 429, "", {"Retry-After": "75"}, None)
        responses = [("test", decision("trigger")), error, ("test", {"trigger": None}),
                     ("test", decision("shell")), ("test", {"shell": None}), ("test", decision("shell"))]
        with patch("model_review.generate_json", side_effect=responses):
            row = replay(self.cases["T03"], self.candidates, True, paced_call(6))
        self.assertTrue(score(row, self.expected["T03"])["correct"])
        self.assertEqual([c["stage"] for c in row["calls"][1:3]], ["extract_facts"] * 2)
        self.assertEqual(row["calls"][1]["http_status"], 429)
        self.assertEqual(sleep.call_count, 5)
        self.assertGreater(sleep.call_args_list[1].args[0], 74)

    @patch.dict("os.environ", {"GEMINI_API_KEY": "test"})
    @patch("evaluate_dialogue.sleep")
    def test_resume_skips_completed_mistakes_and_pauses_after_second_429(self, sleep):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            completed = replay(self.cases["T01"], self.candidates, False)
            completed["correct"] = False
            failed = dict(completed, scenario_id="T02", feedback=self.cases["T02"]["feedback"], error="HTTP 429")
            path.write_text(json.dumps({"mode": "gemini", "cases": [completed, failed]}))
            args = ["evaluate_dialogue.py", "--online", "--resume", "--output", str(path)]
            limited = HTTPError("", 429, "", {}, None)
            with patch("sys.argv", args), patch("model_review.urlopen", side_effect=limited) as api:
                self.assertEqual(main(), 2)
                self.assertEqual(api.call_count, 2)
            rows = json.loads(path.read_text(encoding="utf-8"))["cases"]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0], completed)
            self.assertEqual(rows[1]["scenario_id"], "T02")
            self.assertEqual(rows[1]["error"], "Gemini API returned HTTP 429")
            self.assertGreater(sleep.call_args.args[0], 59)

    def test_environment_alone_cannot_confirm_a_link(self):
        case = self.cases["T10"]
        link = 288972
        responses = [decision(link=link), {"os_version": case["answers"]["os_version"]},
                     decision(link=link), {"trigger": case["answers"]["trigger"]}, decision(link=link)]
        with patch("model_review.generate_json", side_effect=[("test", r) for r in responses]):
            row = replay(case, self.candidates, online=True)
        self.assertEqual(row["turns"][1]["questions"][0]["field"], "trigger")
        self.assertTrue(score(row, self.expected["T10"])["correct"])

    def test_unknown_os_prompts_for_missing_trigger_instead_of_repeating(self):
        responses = [decision(), {"os_version": None, "vscode_version": "1.107.0"},
                     decision(), {"trigger": None}, decision()]
        with patch("model_review.generate_json", side_effect=[("test", r) for r in responses]):
            row = replay(self.cases["T08"], self.candidates, online=True)
        self.assertEqual(row["turns"][1]["questions"][0]["field"], "trigger")
        self.assertTrue(score(row, self.expected["T08"])["correct"])

    def test_invalid_evidence_retries_current_review_with_only_visible_sources(self):
        invalid = decision("trigger")
        invalid["evidence"][0]["issue_number"] = 999999
        responses = [decision("repro_steps"), {"repro_steps": None}, decision("trigger"),
                     {"trigger": None}, invalid, decision("os_version")]
        with patch("model_review.generate_json", side_effect=[("test", r) for r in responses]) as model:
            row = replay(self.cases["T11"], self.candidates, online=True)
        self.assertTrue(score(row, self.expected["T11"])["correct"])
        self.assertEqual(model.call_args_list[-2], model.call_args_list[-1])
        _, context, schema = model.call_args.args
        allowed = schema["properties"]["evidence"]["items"]["properties"]["issue_number"]["enum"]
        self.assertEqual(allowed, [0] + [ticket["issue_number"] for ticket in context["candidates"]])
        self.assertEqual(len(row["calls"]), 6)

    @patch("evaluate_dialogue.sleep")
    def test_service_unavailable_retries_review_after_extraction(self, sleep):
        error = RuntimeError("Gemini API returned HTTP 503")
        error.__cause__ = HTTPError("", 503, "", {}, None)
        responses = [("test", decision("trigger")), ("test", {"trigger": None}), error,
                     ("test", decision("shell")), ("test", {"shell": None}), ("test", decision("os_version"))]
        with patch("model_review.generate_json", side_effect=responses):
            row = replay(self.cases["T11"], self.candidates, online=True)
        self.assertEqual([c["stage"] for c in row["calls"][2:4]], ["review_dialogue"] * 2)
        self.assertTrue(score(row, self.expected["T11"])["correct"])
        self.assertGreater(sleep.call_args.args[0], 9)
