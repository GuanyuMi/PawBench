"""Focused tests for runner anomaly rules."""

import unittest

from pawbench.utils.anomalies import _check_short_transcript


def _message(role: str) -> dict:
    return {"type": "message", "message": {"role": role, "content": []}}


class ShortTranscriptTests(unittest.TestCase):
    def test_flags_user_message_without_assistant_message(self):
        result = _check_short_transcript(
            {"transcript": [_message("user")]}, "", "", ""
        )
        self.assertIsNotNone(result)

    def test_does_not_flag_short_trajectory_with_assistant_message(self):
        result = _check_short_transcript(
            {"transcript": [_message("user"), _message("assistant")]}, "", "", ""
        )
        self.assertIsNone(result)

    def test_does_not_overlap_empty_transcript_rule(self):
        result = _check_short_transcript({"transcript": []}, "", "", "")
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
