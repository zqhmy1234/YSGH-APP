"""Budget the direct backend's serialized Chat Completions input."""

from __future__ import annotations

from langchain_openai import ChatOpenAI

from yishu.context_budget import fit_chat_context


class BudgetedChatOpenAI(ChatOpenAI):
    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        messages = payload.get("messages")
        if messages is not None:
            payload["messages"] = fit_chat_context(
                messages,
                payload.get("tools") or [],
                model=self.model_name,
                output_reserve=payload.get("max_completion_tokens"),
            )
        return payload
