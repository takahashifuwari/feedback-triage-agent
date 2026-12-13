"""Streamlit controls for the shared multi-turn workflow."""

import atexit
import os

import streamlit as st
from langgraph.types import Command

from conversation import build_query
from conversation_store import ConversationStore
from history import ROOT


STATUSES = {"reviewing": "Reviewing", "waiting_for_info": "Waiting for information",
            "ready_for_review": "Ready for review", "completed": "Completed"}


@st.cache_resource(show_spinner=False)
def open_store(path):
    store = ConversationStore(path)
    atexit.register(store.close)
    return store


def page_store():
    return open_store(os.environ.get("TRIAGE_DB_PATH", str(ROOT / "runs" / "conversations.sqlite")))


def page_sessions():
    if "conversations" not in st.session_state:
        st.session_state.conversations = page_store().sessions()
    sessions = st.session_state.conversations
    if "active_conversation" not in st.session_state:
        requested = st.query_params.get("conversation")
        st.session_state.active_conversation = requested if requested in sessions else next(reversed(sessions), None)
    return sessions


def advance(session, command):
    session["store"].advance(session, command)


def start_dialogue(selection, feedback, candidates):
    sessions = page_sessions()
    session = page_store().create(selection, feedback, candidates)
    thread = session["config"]["configurable"]["thread_id"]
    sessions[thread] = session
    st.session_state.active_conversation = thread


def show_conversations(run_offline):
    sessions = page_sessions()
    if not sessions:
        return False
    thread = st.selectbox("Conversation", [None, *reversed(sessions)], key="active_conversation",
                          format_func=lambda key: f"{sessions[key]['feedback']['title']} · {key[:6]}" if key else "Offline result")
    if thread is None:
        st.query_params.pop("conversation", None)
        return False
    st.query_params["conversation"] = thread
    session = sessions[thread]
    graph, config = session["graph"], session["config"]
    state = graph.get_state(config).values
    st.caption(f"Round {state['round']} · {STATUSES[state['status']]} · {session['model'] or 'Gemini'}")
    st.text(state["original_feedback"]["title"])
    with st.expander("Original feedback"):
        st.text(state["original_feedback"]["symptom_summary"])
        if state["original_feedback"]["source_url"]:
            st.markdown(f"[Open original feedback]({state['original_feedback']['source_url']})")
    with st.expander("Current details"):
        st.table([{"Detail": field.replace("_", " ").title(),
                   "Value": "Unknown" if value is None else "\n".join(value) if isinstance(value, list) else str(value)}
                  for field, value in state["facts"].items()])
    if state["turns"]:
        with st.expander("Conversation history"):
            for turn in state["turns"]:
                st.markdown(f"**Round {turn['round']}**")
                for question in turn["questions"]:
                    st.text(question["text"])
                st.text(turn["answer"])

    if session["error"]:
        st.error(f"Gemini review failed. {session['error']}")
        if session["pending_answer"]:
            st.text(f"Submitted answer: {session['pending_answer']}")
        st.button("Run offline rules", on_click=run_offline,
                  args=(session["selection"], dict(build_query(state), title=state["original_feedback"]["title"]), "Offline rules"),
                  help="Use the latest confirmed details.")
        if st.button("Retry saved step", key=f"retry_{thread}"):
            with st.spinner("Retrying review…"):
                advance(session, None)
            st.rerun()
    elif state["decision"]:
        decision = state["decision"]
        titles = {"request_info": "Ask for more information", "link_existing": "Link to an existing issue",
                  "create_new": "Suggest a new issue"}
        st.subheader(titles[decision["action"]])
        for evidence in decision["evidence"]:
            if evidence["source_url"]:
                st.markdown(f"[Issue #{evidence['issue_number']}]({evidence['source_url']})")
            st.text(evidence["observation"])
        if state["status"] == "waiting_for_info":
            for question in decision["questions"]:
                st.markdown(f"**{question['text']}**")
                st.text(f"Why: {question['reason']}")
            with st.form(f"reply_{thread}", clear_on_submit=True):
                answer = st.text_area("Your answer", key=f"answer_{thread}_{state['round']}",
                                      help="Answer in your own words; you can use Chinese.")
                submitted = st.form_submit_button("Submit answer", type="primary")
            if submitted:
                if answer.strip():
                    session["pending_answer"] = answer.strip()
                    with st.spinner("Updating facts and reviewing…"):
                        advance(session, Command(resume={"answer": answer.strip()}))
                    st.rerun()
                else:
                    st.warning("Enter an answer before submitting.")
        elif state["status"] in ("ready_for_review", "completed"):
            if decision["linked_issue_number"] is not None:
                target = next(match["ticket"] for match in state["matches"]
                              if match["ticket"]["issue_number"] == decision["linked_issue_number"])
                st.markdown(f"[Open linked issue #{target['issue_number']}]({target['source_url']})")
            draft_key = f"handoff_{thread}"
            draft = st.text_area("Handoff summary", value=session.get("draft", state["handoff_draft"]), key=draft_key,
                                 height=240, disabled=state["status"] == "completed",
                                 on_change=lambda: session["store"].save_draft(session, st.session_state[draft_key]),
                                 help="Review and edit the draft, then select and copy the text.")
            session["draft"] = draft
            if state["status"] == "completed":
                st.success("Handoff confirmed.")
            elif st.button("Confirm handoff", key=f"confirm_{thread}", type="primary"):
                session["store"].confirm(session, draft)
                st.rerun()

    st.subheader("Similar issues")
    if not state["matches"]:
        st.info("No matching earlier issues were found in the current library.")
    for match in state["matches"]:
        ticket = match["ticket"]
        with st.container(border=True):
            st.markdown(f"[#{ticket['issue_number']}]({ticket['source_url']}) · `{match['score']:.3f}`")
            st.text(ticket["title"])
            st.text(ticket["symptom_summary"])
    return True
