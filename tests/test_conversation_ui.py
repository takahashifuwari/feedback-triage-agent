import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from history import ROOT
from ui_support import DatabasePageTest


def ask(field="input_visible"):
    return {"action": "request_info", "linked_issue_number": None,
            "evidence": [{"issue_number": 293585, "observation": "A distinguishing fact is missing."}],
            "questions": [{"field": field, "text": f"Please clarify {field}.", "reason": "Distinguish symptoms."}]}


def finish(number=None):
    return {"action": "link_existing" if number else "create_new", "linked_issue_number": number,
            "evidence": [{"issue_number": number or 293585, "observation": "Supplied facts support this suggestion."}],
            "questions": []}


def button(app, label):
    return next(item for item in app.button if item.label == label)


def active(app):
    session = app.session_state["conversations"][app.session_state["active_conversation"]]
    return session, session["graph"].get_state(session["config"]).values


def start():
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=10).run()
    app.radio[1].set_value("Gemini")
    button(app, "Run triage").click().run()
    return app


def answer(app, text):
    next(item for item in app.text_area if item.label == "Your answer").set_value(text)
    button(app, "Submit answer").click().run()


class ConversationPageTest(DatabasePageTest, unittest.TestCase):
    def test_page_resumes_twice_then_confirms_edited_handoff(self):
        responses = [ask(), {"input_visible": False}, finish(288707),
                     {"os_version": "Windows x64 6.0.6001", "vscode_version": "1.108.1",
                      "trigger": "Fresh installation; external Command Prompt works"}, finish(288707)]
        with patch("model_review.generate_json", side_effect=[("test-model", row) for row in responses]) as call:
            app = start()
            self.assertFalse(app.exception)
            self.assertIn("Ask for more information", [item.value for item in app.subheader])
            self.assertEqual(call.call_count, 1)
            answer(app, "字符不可见")
            self.assertEqual(active(app)[1]["round"], 1)
            self.assertEqual(active(app)[1]["status"], "waiting_for_info")
            answer(app, "Windows x64 6.0.6001, VS Code 1.108.1; fresh install; external Command Prompt works.")
            self.assertFalse(app.exception)
            self.assertEqual(active(app)[1]["status"], "ready_for_review")
            self.assertIn("Open linked issue #288707", "\n".join(item.value for item in app.markdown))
            thread = app.session_state["active_conversation"]
            app.text_area(key=f"handoff_{thread}").set_value("Reviewed handoff").run()
            button(app, "Confirm handoff").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(active(app)[1]["status"], "completed")
            self.assertEqual(active(app)[1]["handoff_draft"], "Reviewed handoff")
            self.assertTrue(app.text_area(key=f"handoff_{thread}").disabled)
            self.assertIn("Handoff confirmed.", [item.value for item in app.success])
            self.assertEqual(call.call_count, 5)

    def test_unknown_answers_remain_waiting_and_are_visible_in_history(self):
        responses = [ask(), {"input_visible": None}, ask(), {"input_visible": None}, ask()]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]):
            app = start()
            answer(app, "暂时无法检查")
            answer(app, "仍然不知道")
        self.assertFalse(app.exception)
        state = active(app)[1]
        self.assertEqual(state["round"], 2)
        self.assertEqual(state["status"], "waiting_for_info")
        self.assertIsNone(state["facts"]["input_visible"])
        self.assertIn("仍然不知道", [item.value for item in app.text])
        self.assertFalse(any(item.label == "Confirm handoff" for item in app.button))

    def test_empty_answer_does_not_call_model(self):
        with patch("model_review.generate_json", return_value=("test", ask())) as call:
            app = start()
            answer(app, "  ")
            self.assertEqual(call.call_count, 1)
        self.assertEqual(active(app)[1]["round"], 0)
        self.assertIn("Enter an answer", app.warning[0].value)

    def test_rerender_does_not_advance_the_conversation(self):
        with patch("model_review.generate_json", return_value=("test", ask())) as call:
            app = start()
            app.run()
            app.run()
            self.assertEqual(call.call_count, 1)
        self.assertEqual(active(app)[1]["round"], 0)

    def test_extraction_failure_preserves_answer_and_retries_once(self):
        responses = [("test", ask()), RuntimeError("temporary failure"),
                     ("test", {"input_visible": False}), ("test", ask("trigger"))]
        with patch("model_review.generate_json", side_effect=responses) as call:
            app = start()
            answer(app, "The characters are invisible.")
            self.assertFalse(app.exception)
            self.assertIn("temporary failure", app.error[0].value)
            self.assertIn("Submitted answer: The characters are invisible.", [item.value for item in app.text])
            button(app, "Retry saved step").click().run()
            self.assertEqual(call.call_count, 4)
        self.assertFalse(app.exception)
        state = active(app)[1]
        self.assertEqual(state["round"], 1)
        self.assertEqual(len(state["turns"]), 1)
        self.assertFalse(state["facts"]["input_visible"])

    def test_review_failure_retries_from_updated_facts(self):
        responses = [("test", ask()), ("test", {"input_visible": False}),
                     RuntimeError("temporary review failure"), ("test", ask("trigger"))]
        with patch("model_review.generate_json", side_effect=responses) as call:
            app = start()
            answer(app, "Invisible characters.")
            self.assertEqual(active(app)[1]["round"], 1)
            button(app, "Retry saved step").click().run()
            self.assertEqual(call.call_count, 4)
        self.assertFalse(app.exception)
        self.assertEqual(len(active(app)[1]["turns"]), 1)

    def test_sessions_keep_their_own_progress(self):
        with patch("model_review.generate_json", return_value=("test", ask())) as call:
            app = start()
            first = app.session_state["active_conversation"]
            button(app, "Run triage").click().run()
            second = app.session_state["active_conversation"]
            self.assertNotEqual(first, second)
            with patch("model_review.generate_json", side_effect=[("test", {"input_visible": False}), ("test", ask("trigger"))]):
                answer(app, "Invisible characters.")
            self.assertEqual(active(app)[1]["round"], 1)
            app.selectbox(key="active_conversation").select(first).run()
            self.assertEqual(active(app)[1]["round"], 0)
            self.assertIsNone(active(app)[1]["facts"]["input_visible"])
            self.assertEqual(call.call_count, 2)

    def test_drafts_survive_switching_conversations(self):
        responses = [ask("trigger"), {"trigger": "NeonPaste clears output", "repro_steps": ["Run Insert Marker"],
                     "os_version": "Windows x64 6.2.9200", "vscode_version": "1.79.2", "shell": "PowerShell"}, finish(), ask()]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]):
            app = start()
            answer(app, "Windows x64 6.2.9200, VS Code 1.79.2, PowerShell; NeonPaste clears output when I run Insert Marker.")
            first = app.session_state["active_conversation"]
            app.text_area(key=f"handoff_{first}").set_value("Keep this edited draft").run()
            button(app, "Run triage").click().run()
            app.selectbox(key="active_conversation").select(first).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.text_area(key=f"handoff_{first}").value, "Keep this edited draft")

    def test_initial_failures_can_retry_in_the_same_session(self):
        with patch("model_review.generate_json", side_effect=[RuntimeError("temporary failure"), ("test", ask())]):
            app = start()
            thread = app.session_state["active_conversation"]
            button(app, "Retry saved step").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state["active_conversation"], thread)
        self.assertEqual(active(app)[1]["status"], "waiting_for_info")

    def test_browsers_share_local_history_and_keep_their_own_selection(self):
        with patch("model_review.generate_json", return_value=("test", ask())):
            first = start()
            second = start()
        first_id = first.session_state["active_conversation"]
        second_id = second.session_state["active_conversation"]
        self.assertNotEqual(first_id, second_id)
        self.assertIn(first_id, second.session_state["conversations"])
        self.assertEqual(first.session_state["active_conversation"], first_id)
        self.assertNotIn(second_id, first.session_state["conversations"])

    def test_custom_feedback_can_finish_and_confirm_a_new_issue_suggestion(self):
        decision = {"action": "create_new", "linked_issue_number": None,
                    "evidence": [{"issue_number": 0, "observation": "The submitted steps describe an actionable new problem."}],
                    "questions": []}
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=10).run()
        app.radio[0].set_value("New feedback").run()
        app.text_input[0].set_value("Vexing quokka")
        app.text_area[0].set_value("Magenta saxophone.")
        app.text_area[1].set_value("Start the extension.\nInvoke its command.")
        app.radio[1].set_value("Gemini")
        initial = ask("trigger")
        initial["evidence"][0]["issue_number"] = 0
        responses = [initial, {"trigger": "NeonPaste clears output", "repro_steps": ["Run Insert Marker"],
                     "os_version": "Windows x64 6.2.9200", "vscode_version": "1.79.2", "shell": "PowerShell"}, decision]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]) as call:
            button(app, "Run triage").click().run()
            answer(app, "Windows x64 6.2.9200, VS Code 1.79.2, PowerShell; NeonPaste clears output when Insert Marker runs.")
            self.assertFalse(app.exception)
            self.assertEqual(active(app)[1]["original_feedback"]["issue_number"], 0)
            self.assertEqual(active(app)[1]["status"], "ready_for_review")
            self.assertIn("Suggest a new issue", [item.value for item in app.subheader])
            button(app, "Confirm handoff").click().run()
            self.assertEqual(call.call_count, 3)
        self.assertFalse(app.exception)
        self.assertEqual(active(app)[1]["status"], "completed")

    def test_premature_new_suggestion_keeps_the_reply_form_open(self):
        premature = {"action": "create_new", "linked_issue_number": None,
                     "evidence": [{"issue_number": 288707, "observation": "Similar symptom with a different version."}],
                     "questions": []}
        responses = [ask(), {"input_visible": False}, premature]
        with patch("model_review.generate_json", side_effect=[("test", row) for row in responses]):
            app = start()
            answer(app, "字符不可见，只能看到光标闪烁。")
        self.assertFalse(app.exception)
        self.assertEqual(active(app)[1]["status"], "waiting_for_info")
        self.assertIn("Ask for more information", [item.value for item in app.subheader])
        self.assertTrue(any(item.label == "Your answer" for item in app.text_area))
        self.assertFalse(any(item.label == "Confirm handoff" for item in app.button))

    def test_offline_retry_uses_latest_confirmed_facts(self):
        responses = [("test", ask()), ("test", {"input_visible": False}), RuntimeError("review unavailable")]
        with patch("model_review.generate_json", side_effect=responses) as call:
            app = start()
            answer(app, "The typed characters are invisible.")
            button(app, "Run offline rules").click().run()
            self.assertEqual(call.call_count, 3)
        self.assertFalse(app.exception)
        self.assertIsNone(app.session_state["active_conversation"])
        feedback = app.session_state["triage_result"][1]
        self.assertIn("Typed characters are invisible.", feedback["symptom_summary"])
        self.assertEqual(feedback["title"], "Integrated terminal opens but shows no command output")
