"""Streamlit controls for the shared multi-turn workflow."""

import streamlit as st
from langgraph.types import Command

from conversation import build_query, start_conversation
from model_review import extract_facts, review_dialogue
from workflow import build_graph


STATUSES = {"reviewing": "Reviewing", "waiting_for_info": "Waiting for information",
            "ready_for_review": "Ready for review", "completed": "Completed"}


def advance(session, command):
    try:
        session["graph"].invoke(command, session["config"])
    except (RuntimeError, ValueError) as error:
        session["error"] = str(error)
    else:
        session.update(error=None, pending_answer="")


def start_dialogue(selection, feedback, candidates):
    state = start_conversation(feedback)
    session = {"selection": selection, "feedback": feedback, "model": None,
               "config": {"configurable": {"thread_id": state["thread_id"]}},
               "error": None, "pending_answer": ""}

    def call(function, *values):
        model, result = function(*values)
        session["model"] = model
        return result

    session["graph"] = build_graph(candidates, lambda current: call(review_dialogue, current),
                                   extractor=lambda *values: call(extract_facts, *values))
    st.session_state.setdefault("conversations", {})[state["thread_id"]] = session
    st.session_state.active_conversation = state["thread_id"]
    advance(session, state)


def show_conversations(run_offline):
    sessions = st.session_state.get("conversations", {})
    if not sessions:
        return False
    thread = st.selectbox("Conversation", [None, *reversed(sessions)], key="active_conversation",
                          format_func=lambda key: f"{sessions[key]['feedback']['title']} · {key[:6]}" if key else "Offline result")
    if thread is None:
        return False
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
                                 on_change=lambda: session.update(draft=st.session_state[draft_key]),
                                 help="Review and edit the draft, then select and copy the text.")
            session["draft"] = draft
            if state["status"] == "completed":
                st.success("Handoff confirmed.")
            elif st.button("Confirm handoff", key=f"confirm_{thread}", type="primary"):
                graph.update_state(config, {"status": "completed", "handoff_draft": draft})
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
