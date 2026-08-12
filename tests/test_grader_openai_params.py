import json
import unittest
from unittest.mock import patch

from pawbench.grader import _call_openai_compatible_api


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self) -> bytes:
        return b'{"choices":[{"message":{"content":"ok"}}]}'


class JudgeTokenParameterTest(unittest.TestCase):
    def call_and_read_payload(self, model: str) -> dict:
        with patch("pawbench.grader.urllib.request.urlopen", return_value=FakeResponse()) as call:
            result = _call_openai_compatible_api(
                prompt="grade this",
                model=model,
                base_url="https://api.example.com/v1",
                api_key="test-key",
            )
        self.assertEqual(result, "ok")
        request = call.call_args.args[0]
        return json.loads(request.data)

    def test_gpt5_uses_max_completion_tokens(self) -> None:
        payload = self.call_and_read_payload("gpt-5.6-luna")
        self.assertEqual(payload["max_completion_tokens"], 20480)
        self.assertNotIn("max_tokens", payload)
        self.assertNotIn("temperature", payload)

    def test_qwen_keeps_openai_compatible_max_tokens(self) -> None:
        payload = self.call_and_read_payload("Qwen3.5-4B")
        self.assertEqual(payload["max_tokens"], 20480)
        self.assertNotIn("max_completion_tokens", payload)
        self.assertEqual(payload["temperature"], 0.0)


if __name__ == "__main__":
    unittest.main()
