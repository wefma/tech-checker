"""Verify Discord CPU reporting without network access."""

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import cast
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock

import discord
from discord import app_commands

from app.adapters.chatbot.commands import TechCheckCommands
from app.adapters.chatbot.message import (
    CommandDescriptions,
    MessageSettings,
    Response,
)
from app.adapters.chatbot.message.response import Language
from app.config import load_config
from app.use_cases.techcheck_settings import TechCheckSettings
from app.use_cases.techcheck_workflow import TechCheckWorkflow

_SESSION = (123, 456)


class CpuCommandTest(IsolatedAsyncioTestCase):
    """Check the declared option and the command's Discord response."""

    def setUp(self) -> None:
        self.workflow = Mock(spec=TechCheckWorkflow)
        self.responses = Mock(spec=Response)
        self.descriptions = Mock(spec=CommandDescriptions)
        self.descriptions.text.return_value = "Description"
        self.commands = TechCheckCommands(
            check=Mock(),
            workflow=self.workflow,
            responses=self.responses,
            descriptions=self.descriptions,
        )

    def test_cpu_percentage_is_a_required_number_with_bounds(self) -> None:
        command = self.commands.get_command("cpu")
        assert isinstance(command, app_commands.Command)
        (parameter,) = command.parameters

        self.assertEqual(parameter.name, "percent")
        self.assertEqual(parameter.type, discord.AppCommandOptionType.number)
        self.assertTrue(parameter.required)
        self.assertEqual(parameter.min_value, 0)
        self.assertEqual(parameter.max_value, 100)
        self.descriptions.text.assert_any_call("cpu", option="percent")

    async def test_cpu_result_and_next_prompt_share_one_response(self) -> None:
        command = self.commands.get_command("cpu")
        assert isinstance(command, app_commands.Command)
        # Discord supplies the group as the first argument at dispatch.
        callback = cast(
            Callable[[TechCheckCommands, discord.Interaction, float], Awaitable[None]],
            command.callback,
        )
        reply = AsyncMock()
        interaction = cast(
            discord.Interaction,
            SimpleNamespace(
                channel_id=_SESSION[0],
                user=SimpleNamespace(id=_SESSION[1]),
                response=SimpleNamespace(send_message=reply),
            ),
        )
        key = "workflow_cpu_passed"
        continuation = "workflow_game_audio_prompt"
        self.workflow.report_cpu_usage.return_value = (key, continuation)
        self.responses.render.return_value = {
            "content": "CPU passed. Check game audio."
        }

        await callback(self.commands, interaction, 42.5)

        self.workflow.report_cpu_usage.assert_called_once_with(_SESSION, 42.5)
        self.responses.render.assert_called_once_with(
            key,
            continuation=continuation,
        )
        reply.assert_awaited_once_with(content="CPU passed. Check game audio.")


class CpuResponseTest(TestCase):
    """Verify the bundled CPU messages keep the configured limit private."""

    def test_localized_cpu_results_omit_the_configured_limit(self) -> None:
        config = load_config()
        limit = TechCheckSettings.from_config(config).cpu_usage_limit_percent
        response = Response(MessageSettings.from_config(config))
        expected: tuple[tuple[Language, str, str], ...] = (
            ("ja-JP", "合格", "再報告"),
            ("en_US", "passed", "report it again"),
        )

        for language, passed_text, failed_text in expected:
            with self.subTest(language=language):
                localized = response.for_language(language)
                passed = localized.render("workflow_cpu_passed").get("content")
                failed = localized.render("workflow_cpu_failed").get("content")
                assert passed is not None
                assert failed is not None
                self.assertIn(passed_text, passed)
                self.assertIn(failed_text, failed)
                self.assertNotIn(f"{limit:g}", passed)
                self.assertNotIn(f"{limit:g}", failed)
