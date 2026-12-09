"""State contracts for multi-turn triage; graph execution is added next."""

from typing import Literal, TypedDict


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
