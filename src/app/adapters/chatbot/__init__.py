"""Expose the chat adapter entry point for Tech Checker."""

from collections.abc import Mapping

from app.config import Message
from app.use_cases.preflight import Preflight

from .bot import run_discord_bot
from .commands import CheckStream, TechCheckCommands


def run_chatbot(
    *, check: CheckStream, messages: Mapping[str, Message], preflight: Preflight
) -> None:
    """Connect the use cases to the configured chat implementation."""
    commands = TechCheckCommands(
        check=check, messages=messages, preflight=preflight
    )
    run_discord_bot(commands)
