"""Conversation state, fact updates and retrieval queries for multi-turn triage."""

from copy import deepcopy
from typing import Literal, TypedDict, get_args
from uuid import uuid4


Action = Literal["link_existing", "request_info", "create_new"]
Status = Literal["reviewing", "waiting_for_info", "ready_for_review", "completed"]
FactValue = str | bool | list[str] | None
FactField = Literal[
    "symptom_summary", "os_version", "vscode_version", "shell", "error_message",
    "repro_steps", "input_visible", "trigger",
]


class Feedback(TypedDict):
    issue_number: int
    created_at: str
    source_url: str | None
    title: str
    symptom_summary: str
    os_version: str | None
    vscode_version: str | None
    shell: str | None
    error_message: str | None
    repro_steps: list[str]


class FactUpdate(TypedDict):
    field: FactField
    value: FactValue
    source_round: int  # 0 is the original feedback; answers start at 1.


class Question(TypedDict):
    id: str
    field: FactField
    text: str
    reason: str


class Turn(TypedDict):
    round: int
    questions: list[Question]
    answer: str
    updates: list[FactUpdate]


class Match(TypedDict):
    ticket: Feedback
    score: float


class Evidence(TypedDict):
    issue_number: int
    observation: str
    source_url: str | None


class Decision(TypedDict):
    action: Action
    linked_issue_number: int | None
    evidence: list[Evidence]
    questions: list[Question]


class ConversationState(TypedDict):
    thread_id: str
    original_feedback: Feedback
    facts: dict[FactField, FactValue]
    fact_history: list[FactUpdate]
    turns: list[Turn]
    round: int
    answered_question_ids: list[str]
    unresolved_fields: list[FactField]
    matches: list[Match]
    decision: Decision | None
    status: Status
    handoff_draft: str


def start_conversation(feedback: Feedback, thread_id: str | None = None) -> ConversationState:
    """Create an independent conversation at the original feedback time."""
    original = deepcopy(feedback)
    facts = {field: deepcopy(original.get(field)) for field in get_args(FactField)}
    return {
        "thread_id": thread_id or str(uuid4()),
        "original_feedback": original,
        "facts": facts,
        "fact_history": [
            {"field": field, "value": deepcopy(value), "source_round": 0}
            for field, value in facts.items() if value is not None
        ],
        "turns": [], "round": 0, "answered_question_ids": [],
        "unresolved_fields": [], "matches": [], "decision": None,
        "status": "reviewing", "handoff_draft": "",
    }


def record_answer(
    state: ConversationState,
    questions: list[Question],
    answer: str,
    updates: dict[FactField, FactValue],
) -> ConversationState:
    """Apply confirmed field updates and retain the answer with its source round."""
    current = deepcopy(state)
    current["round"] += 1
    changes = [
        {"field": field, "value": deepcopy(value), "source_round": current["round"]}
        for field, value in updates.items()
    ]
    current["facts"].update(deepcopy(updates))
    current["fact_history"].extend(changes)
    current["turns"].append({
        "round": current["round"], "questions": deepcopy(questions),
        "answer": answer, "updates": deepcopy(changes),
    })
    current["answered_question_ids"] = list(dict.fromkeys(
        current["answered_question_ids"] + [q["id"] for q in questions if q["field"] in updates]
    ))
    pending = dict.fromkeys(current["unresolved_fields"] + [q["field"] for q in questions])
    for field, value in updates.items():
        if value in (None, "", []):
            pending[field] = None
        else:
            pending.pop(field, None)
    current["unresolved_fields"] = list(pending)
    current.update(status="reviewing", matches=[], decision=None, handoff_draft="")
    return current


def build_query(state: ConversationState) -> Feedback:
    """Build retrieval input from current facts and the original historical cutoff."""
    facts = state["facts"]
    query = deepcopy(state["original_feedback"])
    query.update({field: deepcopy(value) for field, value in facts.items() if field in query})
    parts = [
        " ".join(value) if isinstance(value, list) else value
        for field, value in facts.items() if field != "input_visible" and value is not None
    ]
    visible = facts["input_visible"]
    if visible is not None:
        parts.append("Typed characters are visible." if visible else "Typed characters are invisible.")
    query.update(title="", symptom_summary=" ".join(part for part in parts if part))
    return query
