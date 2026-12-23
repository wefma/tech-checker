"""Render configured message IDs for Discord."""

import logging
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from io import BytesIO
from string import Template
from typing import Literal, TypedDict

import discord

from app.use_cases.message_request import MessageRequest

from .settings import MessageSettings, MessageTemplate


logger = logging.getLogger(__name__)

type Language = Literal["ja-JP", "en_US"]

_CONTENT_LIMIT = 2000
_EMBED_DESCRIPTION_LIMIT = 4096


class _ResponsePayload(TypedDict, total=False):
    """Hold the keyword arguments for a Discord response."""

    content: str
    embed: discord.Embed


class Response:
    """Build bot replies from validated response templates."""

    def __init__(self, settings: MessageSettings, language: Language | None = None) -> None:
        """Bind the validated message templates."""
        self._settings = settings
        self._language = language

    def for_language(self, language: Language) -> Response:
        """Create a renderer for the selected session language."""
        return Response(self._settings, language)

    def text(self, message_id: str) -> str:
        """Return the configured text in the selected language, if any."""
        return self._text(self._settings.templates[message_id])

    def _text(self, template: MessageTemplate) -> str:
        if self._language == "ja-JP":
            return template.japanese
        if self._language == "en_US":
            return template.english
        if self._language is None:
            return f"{template.japanese}\n{template.english}"
        logger.error("Unsupported response language: %r", self._language)
        raise ValueError("Unsupported response language.")

    def render(
        self,
        message: str | MessageRequest,
        *,
        continuation: str | None = None,
        recipient_mention: str = "",
    ) -> _ResponsePayload:
        """Fill a message and apply Discord's display limits."""
        request = MessageRequest(message) if isinstance(message, str) else message
        text = self.text(request.message_id)
        if request.values:
            text = Template(text).safe_substitute(request.values)
        if continuation is not None:
            text = f"{text}\n\n{self.text(continuation)}"
        color = self._settings.templates[request.message_id].embed_color
        if color is not None:
            description = _truncate_with_ellipsis(text, _EMBED_DESCRIPTION_LIMIT)
            payload: _ResponsePayload = {
                "embed": discord.Embed(description=description, color=color),
            }
            if recipient_mention:
                payload["content"] = recipient_mention
            return payload
        if recipient_mention:
            text = f"{recipient_mention} {text}"
        return {"content": _truncate_with_ellipsis(text, _CONTENT_LIMIT)}

    @contextmanager
    def render_attachments(
        self,
        request: MessageRequest,
    ) -> Generator[list[discord.File]]:
        """Expose in-memory Discord files for the duration of an upload."""
        with ExitStack() as stack:
            files: list[discord.File] = []
            for attachment in request.attachments:
                buffer = stack.enter_context(BytesIO(attachment.data))
                file = discord.File(buffer, filename=attachment.filename)
                stack.callback(file.close)
                files.append(file)
            yield files


def _truncate_with_ellipsis(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"
