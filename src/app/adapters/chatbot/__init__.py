"""Expose the chat adapter entry point for Tech Checker."""

from app.use_cases.techcheck_workflow import TechCheckWorkflow

from .bot import run_discord_bot
from .commands import CheckStream, TechCheckCommands
from .message import CommandDescriptions, MessageSettings, Response


def run_chatbot(
    *,
    check: CheckStream,
    messages: MessageSettings,
    workflow: TechCheckWorkflow
) -> None:
    """Connect the use cases to the configured chat implementation."""
    commands = TechCheckCommands(
        check=check,
        descriptions=CommandDescriptions(messages),
        responses=Response(messages),
        workflow=workflow,
    )
    run_discord_bot(commands)
