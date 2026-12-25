import logging
from collections.abc import AsyncGenerator

logger = logging.getLogger(__name__)


class SwarmSessionManager:
    """
    Manages LangGraph swarm execution.
    """

    def __init__(self, session_adapter):
        self.session_adapter = session_adapter

    async def process_message(
        self, action: str, data: dict, user_msg: str, thread_id: str
    ) -> AsyncGenerator[dict, None]:
        if action in ("chat", "resume", "feedback"):
            async for event in self.session_adapter.process_message(
                action, data, user_msg, thread_id
            ):
                yield event
