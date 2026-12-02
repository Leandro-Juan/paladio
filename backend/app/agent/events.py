from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

# Server-to-Client Event Types
ServerEventType = Literal[
    "history",
    "turn_started",
    "agent_stage",
    "token",
    "tool_call",
    "tool_result",
    "proposal",
    "trip_updated",
    "checkpoints",
    "warning",
    "error",
    "turn_done",
]

# Client-to-Server Message Types
ClientMessageType = Literal[
    "user_message",
    "approve",
    "reject",
    "cancel",
    "undo",
    "clear",
    "list_checkpoints",
    "rewind",
]


class AgentHistoryMessage(BaseModel):
    """A stored conversation entry, without internal metadata."""

    role: Literal["user", "assistant"]
    content: str
    timestamp: float


class AgentServerEvent(BaseModel):
    """Event streamed from server to client over WebSocket."""

    event: ServerEventType
    turn_id: str = ""
    timestamp: float = Field(default_factory=time.time)

    # Payload fields depending on event type
    token: str | None = None
    messages: list[AgentHistoryMessage] | None = None

    # tool_call
    call_id: str | None = None
    tool: str | None = None
    args: dict[str, Any] | None = None

    # tool_result
    ok: bool | None = None
    summary: str | None = None
    change_set: dict[str, Any] | None = None
    data: Any | None = None

    # proposal
    proposal_id: str | None = None
    diff: dict[str, Any] | None = None
    expires_in_seconds: int | None = None

    # trip_updated
    revision: int | None = None
    undo_token: str | None = None
    affected_days: list[int] | None = None
    changed_stop_ids: list[str] | None = None

    # warning / error
    message: str | None = None
    code: str | None = None

    # turn_done
    final_text: str | None = None
    tools_called: list[str] | None = None

    # agent_stage (multi-agent concierge)
    specialist: str | None = None
    stage_summary: str | None = None

    # checkpoints (time-travel / rewind)
    checkpoints: list[dict[str, Any]] | None = None


class AgentClientMessage(BaseModel):
    """Message received from client over WebSocket."""

    type: ClientMessageType
    message: str | None = None
    attachment_ids: list[str] | None = None
    proposal_id: str | None = None
    ui_context: dict[str, Any] | None = None
    undo_token: str | None = None
    revision: int | None = None
    mode: Literal["concierge", "fast"] | None = None
    checkpoint_id: str | None = None
