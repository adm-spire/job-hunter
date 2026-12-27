from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command


def _result_interrupts(result: Any) -> tuple[Any, ...]:
    interrupts = getattr(result, "interrupts", None)
    if interrupts:
        return tuple(interrupts)
    if isinstance(result, dict):
        return tuple(result.get("__interrupt__") or ())
    return ()


def _result_state(result: Any) -> dict[str, Any]:
    value = getattr(result, "value", None)
    if isinstance(value, dict):
        return value
    if isinstance(result, dict):
        return result
    return {}


def message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))
            else:
                parts.append(str(block))
        return "\n".join(part for part in parts if part)
    return str(content)


def last_assistant_text(result: Any) -> str:
    state = _result_state(result)
    for message in reversed(state.get("messages", [])):
        if isinstance(message, AIMessage):
            text = message_text(message).strip()
            if text:
                return text
    return ""


class AgentSession:
    """UI-agnostic wrapper around one operator-agent run.

    Each method returns a list of events:
    - {"type": "assistant_message", "text": ...}
    - {"type": "tool_result", "name": ..., "content": ..., "status": ...}
    - {"type": "approval_request", "request_id": ..., "actions": [...]}
    - {"type": "run_finished", "status": "completed", "final_text": ...}
    """

    def __init__(self, *, agent: Any, config: dict[str, Any], run_id: str | None = None):
        self.agent = agent
        self.config = config
        self.run_id = run_id or uuid.uuid4().hex
        self._seen_messages = 0
        self._last_assistant = ""

    async def begin(self, task: str) -> list[dict[str, Any]]:
        result = await self.agent.ainvoke(
            {"messages": [HumanMessage(content=task)]},
            config=self.config,
            version="v2",
        )
        return self._events(result)

    async def resume(self, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result = await self.agent.ainvoke(
            Command(resume={"decisions": decisions}),
            config=self.config,
            version="v2",
        )
        return self._events(result)

    def _events(self, result: Any) -> list[dict[str, Any]]:
        state = _result_state(result)
        messages = state.get("messages", [])
        events: list[dict[str, Any]] = []
        new_messages = messages[self._seen_messages :]
        self._seen_messages = len(messages)
        for message in new_messages:
            if isinstance(message, AIMessage):
                text = message_text(message).strip()
                if text:
                    self._last_assistant = text
                    events.append({"type": "assistant_message", "text": text})
            elif isinstance(message, ToolMessage):
                content = message_text(message)
                events.append(
                    {
                        "type": "tool_result",
                        "name": message.name or "",
                        "content": content[:2000],
                        "status": getattr(message, "status", "success"),
                    }
                )

        interrupts = _result_interrupts(result)
        if interrupts:
            for interrupt in interrupts:
                value = interrupt.value
                actions = value.get("action_requests", []) if isinstance(value, dict) else []
                events.append(
                    {
                        "type": "approval_request",
                        "request_id": getattr(interrupt, "id", self.run_id),
                        "actions": actions,
                    }
                )
            return events

        final_text = last_assistant_text(result) or self._last_assistant
        events.append(
            {"type": "run_finished", "status": "completed", "final_text": final_text}
        )
        return events
