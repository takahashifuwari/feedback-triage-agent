"""Pause and resume the feedback triage loop with LangGraph."""

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from conversation import ConversationState, build_query, record_answer
from triage import retrieve, validate_action


def build_graph(candidates, reviewer, checkpointer=None, extractor=None):
    """Compile a loop using a reviewer(state) -> Decision and a checkpoint store."""
    def search(state):
        return {"matches": [
            {"ticket": ticket, "score": score}
            for ticket, score in retrieve(build_query(state), candidates)
        ]}

    def decide(state):
        decision = reviewer(state)
        matches = [(match["ticket"], match["score"]) for match in state["matches"]]
        validate_action(decision["action"], decision["linked_issue_number"], matches)
        waiting = decision["action"] == "request_info"
        return {
            "decision": decision,
            "status": "waiting_for_info" if waiting else "ready_for_review",
            "unresolved_fields": list(dict.fromkeys(
                state["unresolved_fields"] + [q["field"] for q in decision["questions"]]
            )) if waiting else [],
        }

    def await_answer(state):
        questions = state["decision"]["questions"]
        response = interrupt({"questions": questions})
        updates = extractor(state, questions, response["answer"]) if extractor else response["updates"]
        return record_answer(state, questions, response["answer"], updates)

    def handoff(state):
        decision = state["decision"]
        matches = [(match["ticket"], match["score"]) for match in state["matches"]]
        link = validate_action(decision["action"], decision["linked_issue_number"], matches)
        lines = [f"Feedback: {state['original_feedback']['title']}"]
        lines.extend(f"{field}: {value}" for field, value in state["facts"].items() if value is not None)
        lines.append(f"Suggested action: {decision['action']}")
        lines.append(f"Linked issue: {link}" if link else "Current library: no credible matching earlier issue found.")
        lines.extend(f"Evidence: {item['observation']} ({item['source_url'] or 'submitted feedback'})"
                     for item in decision["evidence"])
        return {"handoff_draft": "\n".join(lines)}

    graph = StateGraph(ConversationState)
    for name, node in [("search", search), ("decide", decide), ("await_answer", await_answer), ("handoff", handoff)]:
        graph.add_node(name, node)
    graph.add_edge(START, "search")
    graph.add_edge("search", "decide")
    graph.add_conditional_edges("decide", lambda state: state["decision"]["action"], {
        "request_info": "await_answer", "link_existing": "handoff", "create_new": "handoff",
    })
    graph.add_edge("await_answer", "search")
    graph.add_edge("handoff", END)
    return graph.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())
