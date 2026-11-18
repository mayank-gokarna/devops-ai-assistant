"""Chat sessions with the AI assistant. Replies stream as Server-Sent Events."""

from __future__ import annotations

import asyncio
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.agent import run_chat_turn
from ..db import ChatSession, SessionLocal, User, get_db
from ..security.auth import Perm, require

router = APIRouter(prefix="/api/chat", tags=["chat"])
CHAT = Depends(require(Perm.CHAT))


def _own(db: Session, sid: str, user: User) -> ChatSession:
    s = db.get(ChatSession, sid)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Chat session not found")
    return s


@router.get("/sessions")
def list_sessions(user: User = CHAT, db: Session = Depends(get_db)):
    rows = db.scalars(select(ChatSession).where(ChatSession.user_id == user.id)
                      .order_by(ChatSession.updated_at.desc()).limit(100))
    return [{"id": s.id, "title": s.title, "updated_at": s.updated_at.isoformat(),
             "messages": len(s.transcript or [])} for s in rows]


@router.post("/sessions", status_code=201)
def create_session(user: User = CHAT, db: Session = Depends(get_db)):
    s = ChatSession(id=str(uuid.uuid4()), user_id=user.id, api_messages=[], transcript=[])
    db.add(s)
    db.commit()
    return {"id": s.id, "title": s.title, "transcript": []}


@router.get("/sessions/{sid}")
def get_session(sid: str, user: User = CHAT, db: Session = Depends(get_db)):
    s = _own(db, sid, user)
    return {"id": s.id, "title": s.title, "transcript": s.transcript or []}


@router.delete("/sessions/{sid}", status_code=204)
def delete_session(sid: str, user: User = CHAT, db: Session = Depends(get_db)):
    db.delete(_own(db, sid, user))
    db.commit()


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@router.post("/sessions/{sid}/messages")
async def send_message(sid: str, body: MessageIn, user: User = CHAT, db: Session = Depends(get_db)):
    _own(db, sid, user)  # authorisation check up front
    user_id = user.id
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(ev):
        await queue.put(ev)

    async def worker():
        # Own DB session: the request-scoped one may be closed while we stream.
        wdb = SessionLocal()
        try:
            session = wdb.get(ChatSession, sid)
            wuser = wdb.get(User, user_id)
            await run_chat_turn(wdb, session, wuser, body.text, emit)
        except Exception as exc:  # noqa: BLE001
            await emit({"type": "error", "text": f"{type(exc).__name__}: {exc}"})
        finally:
            wdb.close()
            await queue.put(None)

    # The task keeps running (and persists the answer) even if the browser disconnects.
    task = asyncio.create_task(worker())

    async def stream():
        yield ": connected\n\n"
        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            if ev is None:
                break
            yield f"data: {json.dumps(ev, default=str)}\n\n"
        await task

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
