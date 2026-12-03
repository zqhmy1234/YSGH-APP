"""Chat domain package (C-12 conversation state pointer)."""

from app.domain.chat.state_pointer import (
    MAX_EMOTIONAL_TONE_LEN,
    MAX_STATE_POINTER_DATA_CHARS,
    MAX_STATE_POINTER_RENDER_CHARS,
    MAX_TOPIC_LEN,
    MAX_UNANSWERED_ITEM_LEN,
    MAX_UNANSWERED_ITEMS,
    STATE_POINTER_HEADER,
    ChatStatePointerSnapshot,
    StatePointerSource,
    StatePointerTurnInput,
    compute_next_state_pointer,
    empty_state_pointer,
    project_state_pointer_fields,
)

__all__ = [
    "ChatStatePointerSnapshot",
    "MAX_EMOTIONAL_TONE_LEN",
    "MAX_STATE_POINTER_DATA_CHARS",
    "MAX_STATE_POINTER_RENDER_CHARS",
    "MAX_TOPIC_LEN",
    "MAX_UNANSWERED_ITEM_LEN",
    "MAX_UNANSWERED_ITEMS",
    "STATE_POINTER_HEADER",
    "StatePointerSource",
    "StatePointerTurnInput",
    "compute_next_state_pointer",
    "empty_state_pointer",
    "project_state_pointer_fields",
]
