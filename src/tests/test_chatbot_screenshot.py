"""Verify Discord screenshot posting without network access."""

from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import discord

from app.adapters.chatbot.commands import TechCheckCommands
from app.adapters.chatbot.message import CommandDescriptions, Response
from app.adapters.chatbot.message.settings import MessageSettings
from app.use_cases.message_request import MessageAttachment, MessageRequest
from app.use_cases.techcheck_workflow import (
    MonitorRun,
    QualityResult,
    TechCheckWorkflow,
)

_URL = "https://stream.example/live"
_SESSION = (123, 456)
_IMAGE = Path(__file__).parent / "binaries" / "test.png"
_WINDOW_ATTACHMENTS = (
    MessageAttachment("stream-screenshot-window-1.png", b"first frame"),
    MessageAttachment("stream-screenshot-window-2.png", b"second frame"),
    MessageAttachment("stream-screenshot-window-3.png", b"third frame"),
)


def _report_with_frame(
    screenshot: bytes,
    message_id: str = "report",
) -> MessageRequest:
    return MessageRequest(
        message_id,
        attachments=(MessageAttachment("stream-screenshot.png", screenshot),),
    )


class ScreenshotCommandsTest(IsolatedAsyncioTestCase):
    """Exercise the command callbacks and their Discord effects."""

    def setUp(self) -> None:
        self.workflow = Mock(spec=TechCheckWorkflow)
        self.responses = Mock(spec=Response)
        self.responses.render_attachments.side_effect = Response(
            Mock(spec=MessageSettings)
        ).render_attachments
        self.responses.render.side_effect = (
            lambda message, **kwargs: {
                "content": message.message_id
                if isinstance(message, MessageRequest)
                else message
            }
        )
        descriptions = Mock(spec=CommandDescriptions)
        descriptions.text.return_value = "Description"
        self.commands = TechCheckCommands(
            check=Mock(),
            workflow=self.workflow,
            responses=self.responses,
            descriptions=descriptions,
        )
        self.reply = AsyncMock()
        self.post = AsyncMock()
        self.edit = AsyncMock()
        self.interaction = cast(
            discord.Interaction,
            SimpleNamespace(
                channel_id=_SESSION[0],
                user=SimpleNamespace(id=_SESSION[1], mention="<@456>"),
                response=SimpleNamespace(send_message=self.reply),
                followup=SimpleNamespace(send=self.post),
                edit_original_response=self.edit,
            ),
        )
        # Discord stores an unbound group callback and supplies the group at dispatch.
        self.monitor = cast(
            Callable[[TechCheckCommands, discord.Interaction, str], Awaitable[None]],
            self.commands._monitor.callback,
        )
        self.screenshot = cast(
            Callable[[TechCheckCommands, discord.Interaction], Awaitable[None]],
            self.commands._screenshot.callback,
        )
        self.skip = cast(
            Callable[[TechCheckCommands, discord.Interaction], Awaitable[None]],
            self.commands._skip.callback,
        )

    async def test_video_posts_all_window_frames_before_advancing(self) -> None:
        """Upload the report and every window screenshot in one edit."""
        run = MonitorRun(_URL, "video", None)
        report = MessageRequest("report", attachments=_WINDOW_ATTACHMENTS)
        result = QualityResult(True, report, None)
        self.workflow.begin_monitor.return_value = ("started", run)
        self.workflow.measure.return_value = result
        self.workflow.finish_monitor.return_value = "workflow_game_audio_prompt"

        embed = discord.Embed(description="Video report")
        self.responses.render.side_effect = lambda message, **kwargs: (
            {"embed": embed} if message == result.report else {"content": message}
        )
        self.edit.side_effect = partial(
            self._verify_posted_attachments,
            report.attachments,
            None,
            embed,
        )
        await self.monitor(self.commands, self.interaction, _URL)
        self.responses.render_attachments.assert_called_once_with(result.report)
        self.edit.assert_awaited_once()
        self.post.assert_awaited_once()
        self.assertEqual(
            self.responses.render.call_args.kwargs["recipient_mention"], "<@456>"
        )
        edit_call = self.edit.await_args
        assert edit_call is not None
        files = edit_call.kwargs["attachments"]
        self.assertTrue(all(file.fp.closed for file in files))
        self.workflow.begin_monitor.assert_called_once_with(_SESSION, _URL)
        self.workflow.finish_monitor.assert_called_once_with(
            _SESSION, run, result, failure_message="workflow_monitor_error"
        )

    async def test_missing_attachment_and_rejected_post_allow_retry(self) -> None:
        """Release the run without accepting a failed Discord upload."""
        run = MonitorRun(_URL, "video", None)
        self.workflow.begin_monitor.return_value = ("started", run)
        report = MessageRequest("report", attachments=_WINDOW_ATTACHMENTS)
        self.workflow.measure.return_value = QualityResult(
            True, report, None
        )
        self.workflow.finish_monitor.return_value = "workflow_screenshot_retry"

        for attachments, error in (
            ([], None),
            (
                [
                    SimpleNamespace(filename=attachment.filename)
                    for attachment in _WINDOW_ATTACHMENTS[:-1]
                ],
                None,
            ),
            ([SimpleNamespace(filename="incorrect.png")], None),
            ([], discord.HTTPException(Mock(status=403), None)),
        ):
            with self.subTest(attachments=attachments, error=error):
                self.workflow.finish_monitor.reset_mock()
                self.edit.reset_mock()
                self.edit.side_effect = [
                    error or SimpleNamespace(attachments=attachments),
                    SimpleNamespace(attachments=[]),
                ]
                with self.assertLogs("app.adapters.chatbot.commands", "ERROR"):
                    await self.monitor(self.commands, self.interaction, _URL)
                self.workflow.finish_monitor.assert_called_once_with(
                    _SESSION, run, None, failure_message="workflow_screenshot_retry"
                )
                self.assertEqual(self.edit.await_count, 2)
                self.edit.assert_awaited_with(
                    content="workflow_screenshot_retry",
                    embed=None,
                    attachments=[],
                )
                self.post.assert_not_awaited()

    async def test_empty_attachment_skips_upload_and_allows_retry(self) -> None:
        """Keep the current step when there are no captured bytes to send."""
        run = MonitorRun(_URL, "video", None)
        self.workflow.begin_monitor.return_value = ("started", run)
        self.workflow.measure.return_value = QualityResult(
            True,
            _report_with_frame(b""),
            None,
        )
        self.workflow.finish_monitor.return_value = "workflow_screenshot_retry"

        with self.assertLogs("app.adapters.chatbot.commands", "WARNING"):
            await self.monitor(self.commands, self.interaction, _URL)

        self.post.assert_not_awaited()
        self.workflow.finish_monitor.assert_called_once_with(
            _SESSION,
            run,
            None,
            failure_message="workflow_screenshot_retry",
        )
        self.edit.assert_awaited_once_with(
            content="workflow_screenshot_retry",
            embed=None,
            attachments=[],
        )

    async def test_retry_notice_falls_back_to_followup(self) -> None:
        """Report a failed upload even if the original response cannot be edited."""
        run = MonitorRun(_URL, "video", None)
        self.workflow.begin_monitor.return_value = ("started", run)
        self.workflow.measure.return_value = QualityResult(
            True, _report_with_frame(b"frame"), None
        )
        key = "workflow_screenshot_retry"
        self.workflow.finish_monitor.return_value = key
        self.edit.side_effect = discord.HTTPException(Mock(status=403), None)

        with self.assertLogs("app.adapters.chatbot.commands", "ERROR"):
            await self.monitor(self.commands, self.interaction, _URL)

        self.workflow.finish_monitor.assert_called_once_with(
            _SESSION, run, None, failure_message=key
        )
        self.post.assert_awaited_with(content=key)

    async def test_clock_and_image_post_capture(self) -> None:
        """Capture the stored stream for manual overlay checks."""
        screenshot = _IMAGE.read_bytes()
        for step in ("clock", "image"):
            with self.subTest(step=step):
                run = MonitorRun(_URL, step, None)
                self.workflow.begin_screenshot.reset_mock()
                self.workflow.finish_monitor.reset_mock()
                self.workflow.begin_screenshot.return_value = ("started", run)
                key = f"workflow_{step}_confirm"
                result = QualityResult(
                    True,
                    _report_with_frame(screenshot, key),
                    None,
                )
                self.workflow.measure.return_value = result
                self.workflow.finish_monitor.return_value = key
                self.edit.reset_mock()
                self.edit.side_effect = partial(
                    self._verify_posted_attachments,
                    result.report.attachments,
                    key,
                    None,
                )
                await self.screenshot(self.commands, self.interaction)
                self.workflow.begin_screenshot.assert_called_once_with(_SESSION)
                self.workflow.finish_monitor.assert_called_once_with(
                    _SESSION, run, result, failure_message="workflow_screenshot_retry"
                )
                self.edit.assert_awaited_once()
                self.post.assert_not_awaited()

    def _verify_posted_attachments(
        self,
        expected_attachments: tuple[MessageAttachment, ...],
        expected_content: str | None,
        expected_embed: discord.Embed | None,
        **kwargs: object,
    ) -> SimpleNamespace:
        self.assertEqual(kwargs["content"], expected_content)
        self.assertIs(kwargs["embed"], expected_embed)
        self.workflow.finish_monitor.assert_not_called()
        files = cast(list[discord.File], kwargs["attachments"])
        self.assertEqual(
            [(file.filename, file.fp.read()) for file in files],
            [
                (attachment.filename, attachment.data)
                for attachment in expected_attachments
            ],
        )
        return SimpleNamespace(attachments=files)

    async def test_cancel_during_screenshot_upload_does_not_advance(self) -> None:
        """Ignore an upload response that arrives after cancellation."""
        run = MonitorRun(_URL, "video", None)
        self.workflow.begin_monitor.return_value = ("started", run)
        self.workflow.measure.return_value = QualityResult(
            True, _report_with_frame(b"frame"), None
        )
        self.workflow.finish_monitor.return_value = None
        delete = AsyncMock()

        self.edit.side_effect = partial(self._cancel_post, run, delete)
        await self.monitor(self.commands, self.interaction, _URL)
        self.workflow.finish_monitor.assert_called_once_with(
            _SESSION, run, None, failure_message="workflow_screenshot_retry"
        )
        self.edit.assert_awaited_once()
        self.post.assert_not_awaited()
        delete.assert_awaited_once_with()

    @staticmethod
    def _cancel_post(
        run: MonitorRun, delete: AsyncMock, **kwargs: object
    ) -> SimpleNamespace:
        run.stop.set()
        return SimpleNamespace(attachments=kwargs["attachments"], delete=delete)

    async def test_skip_posts_image_outcome_and_patches_prompt(self) -> None:
        """Record that image evidence does not apply and continue."""
        self.workflow.skip.return_value = "workflow_image_skipped"
        await self.skip(self.commands, self.interaction)
        self.responses.render.assert_called_once_with("workflow_image_skipped")
        self.reply.assert_awaited_once()
