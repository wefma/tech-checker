"""Verify Discord response payloads using fixed, local templates."""

from typing import cast
from unittest import TestCase

from discord import Colour

from app.adapters.chatbot.message.response import Language, Response
from app.adapters.chatbot.message.settings import MessageSettings, MessageTemplate
from app.use_cases.message_request import MessageAttachment, MessageRequest


class ResponseTest(TestCase):
    """Cover language selection, decoration, and message length limits."""

    def setUp(self) -> None:
        settings = MessageSettings(
            templates=frozendict(**{
                "measurement": MessageTemplate(
                    "映像: ${bitrate} kbps",
                    "Video: ${bitrate} kbps",
                    0x128040,
                ),
                "continuation": MessageTemplate("続けてください", "Continue"),
                "plain": MessageTemplate("${body}", "${body}"),
                "decorated": MessageTemplate("${body}", "${body}", 0x128040),
            }),
            group_description=MessageTemplate("確認", "Check"),
            commands=frozendict(),
        )
        self.response = Response(settings)

    def test_renders_the_same_request_for_each_language(self) -> None:
        request = MessageRequest(
            "measurement",
            frozendict(**{"bitrate": 4500}),
        )
        cases = (
            (
                self.response.for_language("ja-JP"),
                "映像: 4500 kbps\n\n続けてください",
            ),
            (
                self.response.for_language("en_US"),
                "Video: 4500 kbps\n\nContinue",
            ),
            (
                self.response,
                "映像: 4500 kbps\nVideo: 4500 kbps\n\n続けてください\nContinue",
            ),
        )

        for renderer, expected_description in cases:
            with self.subTest(description=expected_description):
                payload = renderer.render(
                    request,
                    continuation="continuation",
                    recipient_mention="<@123>",
                )
                self.assertEqual(payload.get("content"), "<@123>")
                assert "embed" in payload
                embed = payload["embed"]
                self.assertEqual(embed.description, expected_description)
                self.assertEqual(embed.colour, Colour(0x128040))

    def test_plain_response_includes_the_recipient_mention(self) -> None:
        payload = self.response.for_language("en_US").render(
            "continuation",
            recipient_mention="<@123>",
        )

        self.assertEqual(payload, {"content": "<@123> Continue"})

    def test_render_attachments_exposes_bytes_and_closes_buffers(self) -> None:
        request = MessageRequest(
            "continuation",
            attachments=(
                MessageAttachment("screenshot.png", b"image"),
                MessageAttachment("report.txt", b"report"),
            ),
        )

        with self.response.render_attachments(request) as files:
            self.assertEqual(
                [(file.filename, file.fp.read()) for file in files],
                [("screenshot.png", b"image"), ("report.txt", b"report")],
            )

        self.assertTrue(all(file.fp.closed for file in files))

    def test_render_attachments_yields_empty_list_without_attachments(self) -> None:
        with self.response.render_attachments(MessageRequest("continuation")) as files:
            self.assertEqual(files, [])

    def test_content_limit_includes_the_mention(self) -> None:
        renderer = self.response.for_language("en_US")
        for body_length, expected_last_character in ((1993, "x"), (1994, "…")):
            with self.subTest(body_length=body_length):
                request = MessageRequest(
                    "plain",
                    frozendict(**{"body": "x" * body_length}),
                )

                payload = renderer.render(
                    request,
                    recipient_mention="<@123>",
                )

                expected = "<@123> " + "x" * 1992 + expected_last_character
                self.assertEqual(payload, {"content": expected})

    def test_embed_limit_keeps_text_at_limit_and_truncates_above_it(self) -> None:
        renderer = self.response.for_language("en_US")
        for body_length, expected_last_character in ((4096, "x"), (4097, "…")):
            with self.subTest(body_length=body_length):
                request = MessageRequest(
                    "decorated",
                    frozendict(**{"body": "x" * body_length}),
                )

                payload = renderer.render(request)

                self.assertNotIn("content", payload)
                expected = "x" * 4095 + expected_last_character
                assert "embed" in payload
                self.assertEqual(payload["embed"].description, expected)

    def test_unsupported_language_raises_an_error(self) -> None:
        response = self.response.for_language(cast(Language, "fr-FR"))

        with self.assertLogs(
            "app.adapters.chatbot.message.response",
            level="ERROR",
        ) as logs:
            with self.assertRaisesRegex(
                ValueError,
                "Unsupported response language",
            ):
                response.render("continuation")

        self.assertIn("Unsupported response language: 'fr-FR'", logs.output[0])
