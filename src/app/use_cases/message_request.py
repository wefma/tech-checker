"""Describe a message without binding it to a chat renderer."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MessageRequest:
    """Carry a template ID and the values the chat adapter will interpolate."""

    message_id: str
    values: frozendict[str, str | int | float] = field(default_factory=frozendict)
