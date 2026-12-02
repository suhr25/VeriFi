"""POST /api/chat - the site-wide VeriFi Assistant (session required).
Conversations are not stored server-side; the widget keeps them in the tab."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.routes import db_session
from app.chat import service

router = APIRouter(tags=["chat"])


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)


@router.post("/chat")
def chat(req: ChatRequest, db: Session = Depends(db_session)):
    try:
        return service.chat(db, [m.model_dump() for m in req.messages])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
