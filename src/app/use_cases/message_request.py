"""Describe a message without binding it to a chat renderer."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MessageAttachment:
    """Carry a file to include with a message."""

    filename: str
    data: bytes


@dataclass(frozen=True)
class MessageRequest:
    """Carry a template ID, interpolation values, and attachments."""

    message_id: str
    values: frozendict[str, str | int | float] = field(default_factory=frozendict)
    attachments: tuple[MessageAttachment, ...] = ()
