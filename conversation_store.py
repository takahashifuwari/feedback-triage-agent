"""Keep web conversations and LangGraph checkpoints in one local SQLite file."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from conversation import start_conversation
from history import ROOT
from model_review import extract_facts, review_dialogue
from workflow import build_graph


class ConversationStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.checkpointer = SqliteSaver(self.connection)
        self.checkpointer.setup()
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS conversations (thread_id TEXT PRIMARY KEY, metadata TEXT NOT NULL)")

    def bind(self, thread, metadata, candidates):
        session = dict(metadata, selection=tuple(metadata["selection"]), store=self,
                       config={"configurable": {"thread_id": thread}})

        def call(function, *values):
            model, result = function(*values)
            session["model"] = model
            return result

        session["graph"] = build_graph(candidates, lambda state: call(review_dialogue, state),
                                       checkpointer=self.checkpointer,
                                       extractor=lambda *values: call(extract_facts, *values))
        return session

    def sessions(self):
        candidates = json.loads((ROOT / "data" / "seed_issues.json").read_text(encoding="utf-8"))
        with closing(sqlite3.connect(self.path)) as connection:
            rows = connection.execute("SELECT thread_id, metadata FROM conversations ORDER BY rowid").fetchall()
        return {thread: self.bind(thread, json.loads(metadata), candidates) for thread, metadata in rows}

    def save(self, session):
        metadata = {key: session[key] for key in ("selection", "feedback", "model", "error", "pending_answer", "draft")
                    if key in session}
        thread = session["config"]["configurable"]["thread_id"]
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("INSERT INTO conversations VALUES (?, ?) ON CONFLICT(thread_id) DO UPDATE SET metadata=excluded.metadata",
                               (thread, json.dumps(metadata, ensure_ascii=False)))

    def create(self, selection, feedback, candidates):
        state = start_conversation(feedback)
        session = self.bind(state["thread_id"], {"selection": selection, "feedback": feedback, "model": None,
                                               "error": None, "pending_answer": ""}, candidates)
        self.advance(session, state)
        return session

    def advance(self, session, command):
        self.save(session)
        try:
            session["graph"].invoke(command, session["config"])
        except (RuntimeError, ValueError) as error:
            session["error"] = str(error)
        else:
            session.update(error=None, pending_answer="")
        self.save(session)

    def save_draft(self, session, draft):
        session["draft"] = draft
        self.save(session)

    def confirm(self, session, draft):
        session["graph"].update_state(session["config"], {"status": "completed", "handoff_draft": draft})
        self.save_draft(session, draft)

    def close(self):
        self.connection.close()
