"""자동 수리가 멈춘 까닭을 사람이 할 일로 옮기는 자리 (.github/why_stopped.py)."""
import importlib.util
import json
import unittest
from pathlib import Path

_path = Path(__file__).resolve().parents[1] / ".github" / "why_stopped.py"
_spec = importlib.util.spec_from_file_location("why_stopped", _path)
why = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(why)


class WhyStoppedTests(unittest.TestCase):
    def read(self, said, **extra):
        rows = [{"type": "system"}, {"type": "result", "result": said, **extra}]
        return why.explain(why.last_result(json.dumps(rows)))

    def test_login_and_limit_are_told_apart(self):
        for said in ("Failed to authenticate. API Error: 401 Invalid bearer token",
                     "Invalid API key · Please run /login",
                     "OAuth token has expired"):
            self.assertEqual(self.read(said), why.LOGIN, said)
        for said in ("You've hit your limit · resets 3pm", "API Error: 429 rate_limit_error"):
            self.assertEqual(self.read(said), why.LIMIT, said)

    def test_ran_out_of_turns(self):
        self.assertEqual(self.read(None, subtype="error_max_turns"), why.TURNS)

    def test_unknown_or_missing_log_still_says_something(self):
        self.assertEqual(self.read("무언가 다른 말"), why.OTHER)
        self.assertEqual(why.explain(why.last_result("")), why.OTHER)
        self.assertEqual(why.explain(why.last_result("[]")), why.OTHER)


if __name__ == "__main__":
    unittest.main()
