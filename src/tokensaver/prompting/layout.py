"""Stable prefix first, variable part after: the shape every prompt is sent in."""

from dataclasses import dataclass
from typing import Any

from tokensaver.prompting.prefix import StablePrefix
from tokensaver.providers import ChatCompletionRequest, ChatMessage

PREFIX_ROLES = frozenset({"system", "developer"})


@dataclass(frozen=True)
class PromptLayout:
    request: ChatCompletionRequest  # what the provider receives
    prefix: (
        StablePrefix | None
    )  # None: no tools and no leading system/developer message

    def prefix_request(self) -> ChatCompletionRequest:
        """The request cut down to its stable prefix alone (for counting its tokens)."""
        assert self.prefix is not None, "no stable prefix"
        return self.request.model_copy(update={"messages": list(self.prefix.messages)})


def build_layout(
    request: ChatCompletionRequest, context_block: str | None = None
) -> PromptLayout:
    """Place `context_block` (one system message) after the leading system and developer
    messages. Nothing else moves: a later system message stays in the variable part."""
    messages = list(request.messages)
    leading = 0
    while leading < len(messages) and messages[leading].role in PREFIX_ROLES:
        leading += 1
    if context_block is not None:
        messages.insert(leading, ChatMessage(role="system", content=context_block))
        leading += 1

    tools = _tools(request)
    prefix = (
        StablePrefix(tools=tools, messages=tuple(messages[:leading]))
        if tools or leading
        else None
    )
    laid_out = (
        request
        if context_block is None
        else request.model_copy(update={"messages": messages})
    )
    return PromptLayout(request=laid_out, prefix=prefix)


def _tools(request: ChatCompletionRequest) -> tuple[dict[str, Any], ...]:
    tools = (request.model_extra or {}).get("tools")
    if not isinstance(tools, list):
        return ()
    return tuple(t for t in tools if isinstance(t, dict))
