"""The Q&A history: every conversation with the agent, kept per repository in ``chats.db``.

A chat is a list of turns; a turn is the question, what was selected on the map, and the events
the page drew for the answer (text, tool calls, flow cards, errors), so reopening a chat shows it
as it was without asking the agent again. The agents' own sessions are not kept (each backend
runs without session persistence): going on with an old chat in a new agent session starts it
with :func:`replay`, the earlier questions and answers in short.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path

TITLE_CHARS = 80
REPLAY_CHARS = 24_000  # all of the replay: the newest turns first, older ones are left out
REPLAY_ANSWER_CHARS = 4_000  # one answer, or one question, in the replay


def compact(events: list[dict]) -> list[dict]:
    """What to keep of a turn's events: the ones the page draws, with text deltas joined."""
    out: list[dict] = []
    for e in events:
        t = e.get("type")
        if t == "text_delta":
            if out and out[-1]["type"] == "text_delta":
                out[-1] = {"type": "text_delta", "delta": out[-1]["delta"] + e["delta"]}
            else:
                out.append({"type": "text_delta", "delta": e["delta"]})
        elif t in ("tool", "flow", "error"):
            out.append(e)
    return out


def answer_text(events: list[dict]) -> str:
    """A turn's answer as the agent can read it again: its text, and each flow card in one line."""
    parts = []
    for e in events:
        if e["type"] == "text_delta":
            parts.append(e["delta"])
        elif e["type"] == "flow":
            steps = " -> ".join(s["id"] for s in e.get("steps", []))
            parts.append(f"\n[flow card shown: {e.get('title', '')}: {steps}]\n")
    return "".join(parts).strip()


def replay(turns: list[dict]) -> str:
    """The earlier turns of a chat, said before the next question in a new agent session."""
    lines: list[str] = []
    used = 0
    left_out = 0
    for turn in reversed(turns):
        answer = answer_text(turn["events"])
        if len(answer) > REPLAY_ANSWER_CHARS:
            answer = answer[:REPLAY_ANSWER_CHARS] + " […]"
        if not answer:
            answer = "(no answer: it was stopped)" if turn["aborted"] or turn["ended"] is None else "(no answer)"
        focus = turn.get("focus") or []
        looking = ""
        if focus:  # the question may say only "this": what it was about
            looking = " (looking at " + ", ".join(f"`{f}`" for f in focus[:5]) + \
                (f" and {len(focus) - 5} more" if len(focus) > 5 else "") + ")"
        question = turn["question"]
        if len(question) > REPLAY_ANSWER_CHARS:  # a pasted log, say
            question = question[:REPLAY_ANSWER_CHARS] + " […]"
        block = f"User{looking}: {question}\nYou: {answer}\n"
        if used + len(block) > REPLAY_CHARS and lines:
            left_out = len(turns) - len(lines)
            break
        lines.append(block)
        used += len(block)
    if not lines:
        return ""
    head = ("(This conversation goes on from an earlier session, restored from Trigpoint's history. "
            "You no longer have the code you read then: use the tools again when you need it.")
    if left_out:
        head += f" The {left_out} oldest exchanges are left out."
    return head + ")\n\n" + "\n".join(reversed(lines)) + "\n(Now the user asks:)\n\n"


class ChatStore:
    def __init__(self, path: Path):
        self._lock = threading.Lock()
        try:
            self.conn = self._open(path)
        except sqlite3.OperationalError:
            raise  # locked, or no access: the history is not damaged, so it is never set aside
        except sqlite3.DatabaseError:  # damaged: it must not stop the Q&A, so set it aside, start over
            path.replace(path.with_name(path.name + ".broken"))
            self.conn = self._open(path)

    @classmethod
    def _open(cls, path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path, check_same_thread=False)
        try:
            cls._schema(conn)
        except sqlite3.Error:
            conn.close()  # before the file is moved aside (Windows keeps an open file in place)
            raise
        return conn

    @staticmethod
    def _schema(conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, "
                     "created REAL NOT NULL, updated REAL NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS turns (chat TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE, "
                     "seq INTEGER NOT NULL, question TEXT NOT NULL, focus TEXT NOT NULL, events TEXT NOT NULL, "
                     "aborted INTEGER NOT NULL DEFAULT 0, agent TEXT NOT NULL, model TEXT NOT NULL, "
                     "commit_id TEXT NOT NULL, started REAL NOT NULL, ended REAL, PRIMARY KEY (chat, seq))")
        conn.commit()

    def _create(self, question: str, now: float) -> str:
        """A new chat, named after its first question (holding the lock, in a transaction)."""
        title = " ".join(question.split())
        if len(title) > TITLE_CHARS:
            title = title[:TITLE_CHARS - 1] + "…"
        cid = secrets.token_hex(8)
        self.conn.execute("INSERT INTO chats (id, title, created, updated) VALUES (?,?,?,?)", (cid, title, now, now))
        return cid

    def list(self) -> list[dict]:
        """Every chat, the latest first."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT c.id, c.title, c.created, c.updated, COUNT(t.seq) FROM chats c "
                "LEFT JOIN turns t ON t.chat = c.id GROUP BY c.id ORDER BY c.updated DESC").fetchall()
        return [{"id": r[0], "title": r[1], "created": r[2], "updated": r[3], "turns": r[4]} for r in rows]

    def turns(self, cid: str) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT question, focus, events, aborted, agent, model, commit_id, started, ended FROM turns "
                "WHERE chat=? ORDER BY seq", (cid,)).fetchall()
        return [{"question": r[0], "focus": json.loads(r[1]), "events": json.loads(r[2]), "aborted": bool(r[3]),
                 "agent": r[4], "model": r[5], "commit": r[6], "started": r[7], "ended": r[8]} for r in rows]

    def get(self, cid: str) -> dict | None:
        with self._lock:
            row = self.conn.execute("SELECT id, title, created, updated FROM chats WHERE id=?", (cid,)).fetchone()
        if row is None:
            return None
        return {"id": row[0], "title": row[1], "created": row[2], "updated": row[3], "turns": self.turns(cid)}

    def start_turn(self, cid: str | None, question: str, focus: list[str], agent: str, model: str,
                   commit: str) -> tuple[str, int]:
        """Keep the question as soon as it is asked: a turn whose answer never ends still shows it.
        In chat ``cid``; a new chat when it is None or gone. Returns (chat, turn number)."""
        now = time.time()
        with self._lock, self.conn:
            if cid is None or self.conn.execute("SELECT 1 FROM chats WHERE id=?", (cid,)).fetchone() is None:
                cid = self._create(question, now)
            seq = self.conn.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM turns WHERE chat=?", (cid,)).fetchone()[0]
            self.conn.execute("INSERT INTO turns (chat, seq, question, focus, events, agent, model, commit_id, started) "
                              "VALUES (?,?,?,?,?,?,?,?,?)",
                              (cid, seq, question, json.dumps(list(focus), ensure_ascii=False), "[]", agent, model,
                               commit, now))
            self.conn.execute("UPDATE chats SET updated=? WHERE id=?", (now, cid))
        return cid, seq

    def end_turn(self, cid: str, seq: int, events: list[dict], aborted: bool) -> None:
        now = time.time()
        with self._lock, self.conn:
            self.conn.execute("UPDATE turns SET events=?, aborted=?, ended=? WHERE chat=? AND seq=?",
                              (json.dumps(compact(events), ensure_ascii=False), int(aborted), now, cid, seq))
            self.conn.execute("UPDATE chats SET updated=? WHERE id=?", (now, cid))

    def rename(self, cid: str, title: str) -> bool:
        title = " ".join(title.split())[:TITLE_CHARS]
        if not title:
            return False
        with self._lock, self.conn:
            return self.conn.execute("UPDATE chats SET title=? WHERE id=?", (title, cid)).rowcount > 0

    def delete(self, cid: str) -> bool:
        with self._lock, self.conn:
            return self.conn.execute("DELETE FROM chats WHERE id=?", (cid,)).rowcount > 0
