"""Recover real SQLite checkpoints after browser and process restarts."""

import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from conversation_store import ConversationStore
from history import ROOT
from test_conversation_ui import active, answer, ask, button, finish, start
from ui_support import DatabasePageTest


class PersistenceTest(DatabasePageTest, unittest.TestCase):
    def reopen_page(self, thread=None):
        self.restart_store()
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=10)
        if thread:
            app.query_params["conversation"] = thread
        return app.run()

    def test_refresh_keeps_current_thread_facts_history_and_round(self):
        responses = [ask(), {"input_visible": False, "vscode_version": "1.108.1"}, ask("trigger")]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]) as call:
            app = start()
            answer(app, "字符不可见；更正 VS Code 为 1.108.1。")
            thread = app.session_state["active_conversation"]
            before = active(app)[1]
            restored = self.reopen_page(thread)
            self.assertEqual(active(restored)[1], before)
            self.assertEqual(call.call_count, 3)
        self.assertFalse(restored.exception)
        state = active(restored)[1]
        self.assertEqual(state["round"], 1)
        self.assertFalse(state["facts"]["input_visible"])
        self.assertEqual(state["facts"]["vscode_version"], "1.108.1")
        self.assertIn("更正 VS Code", state["turns"][0]["answer"])
        self.assertEqual(restored.query_params["conversation"], thread)
        with patch("model_review.generate_json", side_effect=[("test", {"trigger": "Fresh installation"}), ("test", ask("shell"))]):
            answer(restored, "Fresh installation.")
        self.assertFalse(restored.exception)
        self.assertEqual(active(restored)[1]["round"], 2)

    def test_root_url_restores_latest_and_url_can_select_older_conversation(self):
        with patch("model_review.generate_json", return_value=("test", ask())):
            app = start()
            first = app.session_state["active_conversation"]
            button(app, "Run triage").click().run()
            second = app.session_state["active_conversation"]
        with patch("model_review.generate_json") as call:
            restored = self.reopen_page()
            self.assertEqual(restored.session_state["active_conversation"], second)
            older = self.reopen_page(first)
            self.assertEqual(older.session_state["active_conversation"], first)
            self.assertEqual(len(older.session_state["conversations"]), 2)
            call.assert_not_called()
        self.assertFalse(older.exception)

    def test_unknown_fact_and_its_source_survive_restart(self):
        with patch("model_review.generate_json", side_effect=[("test", ask()), ("test", {"input_visible": None}), ("test", ask())]):
            app = start()
            answer(app, "目前无法检查。")
        restored = self.reopen_page()
        state = active(restored)[1]
        self.assertFalse(restored.exception)
        self.assertIsNone(state["facts"]["input_visible"])
        self.assertEqual(state["status"], "waiting_for_info")
        self.assertEqual(state["turns"][0]["answer"], "目前无法检查。")
        self.assertEqual(state["fact_history"][-1]["field"], "input_visible")

    def test_draft_and_confirmed_handoff_survive_two_restarts(self):
        responses = [ask("trigger"), {"trigger": "NeonPaste clears output", "repro_steps": ["Run Insert Marker"],
                     "os_version": "Windows x64 6.2.9200", "vscode_version": "1.79.2", "shell": "PowerShell"}, finish()]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]):
            app = start()
            answer(app, "NeonPaste clears output; PowerShell on Windows x64 6.2.9200 and VS Code 1.79.2.")
            thread = app.session_state["active_conversation"]
            app.text_area(key=f"handoff_{thread}").set_value("人工编辑的交接摘要").run()
        with patch("model_review.generate_json") as call:
            restored = self.reopen_page(thread)
            self.assertEqual(restored.text_area(key=f"handoff_{thread}").value, "人工编辑的交接摘要")
            button(restored, "Confirm handoff").click().run()
            completed = self.reopen_page(thread)
            self.assertEqual(active(completed)[1]["status"], "completed")
            self.assertEqual(active(completed)[1]["handoff_draft"], "人工编辑的交接摘要")
            self.assertTrue(completed.text_area(key=f"handoff_{thread}").disabled)
            call.assert_not_called()
        self.assertFalse(completed.exception)

    def test_failures_resume_after_restart_without_duplicate_answers(self):
        for phase in ("initial", "extract", "review"):
            with self.subTest(phase=phase):
                with patch("model_review.generate_json", side_effect=[RuntimeError("temporary failure")] if phase == "initial" else [("test", ask())]):
                    app = start()
                if phase != "initial":
                    responses = [RuntimeError("temporary failure")] if phase == "extract" else [("test", {"input_visible": False}), RuntimeError("temporary failure")]
                    with patch("model_review.generate_json", side_effect=responses):
                        answer(app, "字符不可见。")
                thread = app.session_state["active_conversation"]
                restored = self.reopen_page(thread)
                self.assertIn("temporary failure", restored.error[0].value)
                if phase != "initial":
                    self.assertIn("Submitted answer: 字符不可见。", [item.value for item in restored.text])
                retry = [("test", {"input_visible": False}), ("test", ask("trigger"))] if phase == "extract" else [("test", ask("trigger"))]
                with patch("model_review.generate_json", side_effect=retry) as call:
                    button(restored, "Retry saved step").click().run()
                    self.assertEqual(call.call_count, len(retry))
                self.assertFalse(restored.exception)
                self.assertFalse(restored.error)
                state = active(restored)[1]
                self.assertEqual(state["round"], 0 if phase == "initial" else 1)
                self.assertEqual(len(state["turns"]), state["round"])

    def test_distinct_database_files_keep_independent_histories(self):
        with patch("model_review.generate_json", return_value=("test", ask())):
            start()
        with closing(ConversationStore(Path(self.database_path).with_name("other.sqlite"))) as other:
            self.assertEqual(other.sessions(), {})

    def test_checkpoint_resumes_in_a_new_python_process(self):
        setup = '''
import json, sys
from conversation_store import ConversationStore
from history import ROOT
from langgraph.types import Command
feedback = json.loads((ROOT / "eval/dev_queries.json").read_text(encoding="utf-8"))[0]
candidates = json.loads((ROOT / "data/seed_issues.json").read_text(encoding="utf-8"))
def ask(state):
    return {"action": "request_info", "linked_issue_number": None, "evidence": [],
            "questions": [{"id": "q1", "field": "input_visible", "text": "Visible?", "reason": "Clarify."}]}
'''
        create = setup + '''
from unittest.mock import patch
with patch("conversation_store.review_dialogue", side_effect=lambda state: ("test", ask(state))):
    store = ConversationStore(sys.argv[1])
    session = store.create(("Example", feedback["issue_number"]), feedback, candidates)
    print(session["config"]["configurable"]["thread_id"])
    store.close()
'''
        resume = setup + '''
from unittest.mock import patch
store = ConversationStore(sys.argv[1])
session = store.sessions()[sys.argv[2]]
with patch("conversation_store.extract_facts", return_value=("test", {"input_visible": False})), patch("conversation_store.review_dialogue", side_effect=lambda state: ("test", ask(state))):
    session["pending_answer"] = "字符不可见。"
    store.advance(session, Command(resume={"answer": "字符不可见。"}))
assert session["error"] is None, session["error"]
state = session["graph"].get_state(session["config"]).values
assert state["round"] == 1 and state["facts"]["input_visible"] is False
store.close()
'''
        first = subprocess.run([sys.executable, "-c", create, self.database_path], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True)
        subprocess.run([sys.executable, "-c", resume, self.database_path, first.stdout.strip()], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", check=True)
        with closing(ConversationStore(self.database_path)) as store:
            session = next(iter(store.sessions().values()))
            state = session["graph"].get_state(session["config"]).values
            self.assertEqual(state["round"], 1)
            self.assertEqual(len(state["turns"]), 1)
            self.assertEqual(state["turns"][0]["answer"], "字符不可见。")
