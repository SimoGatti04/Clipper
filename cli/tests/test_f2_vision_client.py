"""Synthetic-only tests for the provider-agnostic OpenAI-compatible VLM client."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from cli.modules import game_detector


class OpenAICompatibleVisionTests(unittest.TestCase):
    def _make_frame(self, directory: Path, name: str = "frame.png") -> Path:
        path = directory / name
        Image.new("RGB", (64, 64), (20, 120, 200)).save(path)
        return path

    def test_parse_vision_game_response_handles_json_fences_and_unknown(self):
        self.assertEqual(
            game_detector._parse_vision_game_response('{"game": "Example Quest", "confidence": "high"}'),
            ("Example Quest", "high"),
        )
        self.assertEqual(
            game_detector._parse_vision_game_response('```json\n{"game": "Sample Racer", "confidence": "medium"}\n```'),
            ("Sample Racer", "medium"),
        )
        self.assertEqual(
            game_detector._parse_vision_game_response('{"game": "unknown", "confidence": "low"}'),
            (None, "low"),
        )
        self.assertEqual(
            game_detector._parse_vision_game_response("Plain Title"),
            ("Plain Title", "medium"),
        )
        self.assertEqual(
            game_detector._parse_vision_game_response('{\n  "game": "Example Quest",\n  "confidence": "high"'),
            ("Example Quest", "low"),
        )
        self.assertEqual(
            game_detector._parse_vision_game_response("{\n"),
            (None, "low"),
        )

    def test_detect_game_openai_compatible_sends_multiframe_and_canonicalizes_igdb(self):
        with tempfile.TemporaryDirectory() as tmp:
            frames = [
                self._make_frame(Path(tmp), "f1.png"),
                self._make_frame(Path(tmp), "f2.png"),
                self._make_frame(Path(tmp), "f3.png"),
            ]
            fake_resp = MagicMock()
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": '{"game": "Ex Quest", "confidence": "high"}'}}]
            }
            fake_resp.raise_for_status.return_value = None
            config = {
                "vision": {
                    "provider": "openai_compatible",
                    "base_url": "http://127.0.0.1:8000/v1",
                    "model": "example-vlm-8b-4bit",
                    "api_key": "local-test-key",
                    "enable_thinking": False,
                },
                "igdb": {"client_id": "id", "client_secret": "secret"},
            }
            with patch.object(game_detector.requests, "post", return_value=fake_resp) as mock_post, \
                 patch.object(game_detector, "validate_game_igdb", return_value="Example Quest") as mock_igdb:
                result = game_detector.detect_game(frames, config, path_hint="archive/season-2/clip.mp4")

            self.assertEqual(result, "Example Quest")
            self.assertEqual(mock_post.call_count, 1)
            called_url = mock_post.call_args.args[0]
            called_payload = mock_post.call_args.kwargs["json"]
            called_headers = mock_post.call_args.kwargs["headers"]
            self.assertEqual(called_url, "http://127.0.0.1:8000/v1/chat/completions")
            self.assertEqual(called_payload["model"], "example-vlm-8b-4bit")
            self.assertEqual(called_payload["chat_template_kwargs"], {"enable_thinking": False})
            self.assertEqual(called_headers["Authorization"], "Bearer local-test-key")
            content_items = called_payload["messages"][0]["content"]
            image_items = [item for item in content_items if item["type"] == "image_url"]
            self.assertEqual(len(image_items), 3)
            prompt_text = content_items[0]["text"]
            self.assertIn("archive/season-2/clip.mp4", prompt_text)
            mock_igdb.assert_called_once_with("Ex Quest", config)

    def test_unload_is_noop_for_openai_compatible(self):
        config = {"vision": {"provider": "openai_compatible"}}
        with patch.object(game_detector.requests, "post", side_effect=AssertionError("must not call ollama")):
            game_detector.unload_vision_model(config)


if __name__ == "__main__":
    unittest.main()
