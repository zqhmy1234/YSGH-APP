"""Preview fetched pages for the model while retaining full text in tool history."""

import json
from collections.abc import Sequence

from langchain_core.messages import BaseMessage, ToolMessage

WEB_PREVIEW_CHARS = 2_000


def _fetched_page(message: BaseMessage) -> dict | None:
    if (
        not isinstance(message, ToolMessage)
        or message.name != "fetch_url_content"
        or not isinstance(message.content, str)
    ):
        return None
    try:
        data = json.loads(message.content)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("success") is not True:
        return None
    text = data.get("text_content")
    if not isinstance(text, str) or not text.strip():
        return None
    return data


def project_web_result(message: BaseMessage) -> BaseMessage:
    page = _fetched_page(message)
    if page is None or page.get("preview_only") is not True:
        return message
    text = page["text_content"]
    page.update(
        text_content=text[:WEB_PREVIEW_CHARS],
        text_length=len(text),
        preview_truncated=len(text) > WEB_PREVIEW_CHARS,
        source_call_id=message.tool_call_id,
    )
    return message.model_copy(update={"content": json.dumps(page, ensure_ascii=False, separators=(",", ":"))})


def resolve_fetched_page(messages: Sequence[BaseMessage], source_call_id: str) -> dict | None:
    """Read a successful fetch in this conversation's tool history."""
    for message in reversed(messages):
        if isinstance(message, ToolMessage) and message.tool_call_id == source_call_id:
            page = _fetched_page(message)
            if (
                page is not None
                and page.get("preview_only") is True
                and page.get("text_length") == len(page["text_content"])
            ):
                return page
    return None
