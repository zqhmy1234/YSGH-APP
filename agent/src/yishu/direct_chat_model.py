"""Budget the direct backend's serialized Chat Completions input."""

from __future__ import annotations

from langchain_openai import ChatOpenAI

from yishu.context_budget import fit_chat_context
from yishu.turn_markers import user_non_boundary_indices


class BudgetedChatOpenAI(ChatOpenAI):
    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        messages = payload.get("messages")
        if messages is not None:
            source_messages = self._convert_input(input_).to_messages()
            reserve = payload.get("max_completion_tokens")
            if reserve is None:
                reserve = payload.get("max_tokens")
            payload["messages"] = fit_chat_context(
                messages,
                payload.get("tools") or [],
                model=self.model_name,
                output_reserve=reserve if type(reserve) is int else None,
                non_boundary_indices=user_non_boundary_indices(source_messages, messages),
            )
        return payload
