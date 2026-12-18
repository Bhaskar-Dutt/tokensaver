"""The stable prompt prefix and its hash.

The stable prefix is what a provider with prompt caching can reuse across requests: the tool
definitions, then the leading system and developer messages, then the gateway's context block.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from tokensaver.providers import ChatMessage


@dataclass(frozen=True)
class StablePrefix:
    tools: Sequence[dict[str, Any]]
    messages: Sequence[ChatMessage]

    @cached_property
    def canonical(self) -> bytes:
        """JSON with sorted keys and no extra whitespace, UTF-8. Every message field counts
        (role, content, name, ...); list content keeps its order."""
        document = {
            "tools": list(self.tools),
            "messages": [m.model_dump(exclude_none=True) for m in self.messages],
        }
        text = json.dumps(
            document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return text.encode()

    @cached_property
    def hash(self) -> str:
        """SHA-256 hex digest (64 characters) of the canonical form."""
        return hashlib.sha256(self.canonical).hexdigest()
