"""무료 서버가 잠들지 않게 스스로 두드린다 (ADR-0058).

Render 무료 웹서비스는 15분 동안 들어오는 요청이 없으면 꺼지고, 다음 방문자가 켜지는 데
약 1분을 낸다. 지키는 것은 셋이다 — **켤 곳에서만 켜지는가**, **15분보다 자주인가**,
**한 번 실패해도 계속 도는가**.
"""
from __future__ import annotations

import unittest

from src.web import keep_awake

RENDER = {"KEEP_AWAKE": "1", "RENDER_EXTERNAL_URL": "https://example.onrender.com"}


class TargetTests(unittest.TestCase):
    def test_off_unless_asked(self):
        self.assertIsNone(keep_awake.target_url({}))
        self.assertIsNone(keep_awake.target_url({"RENDER_EXTERNAL_URL": "https://x"}))

    def test_off_when_the_public_address_is_unknown(self):
        """로컬에는 이 변수가 없다 — 자기 자신을 두드릴 이유도 없다."""
        self.assertIsNone(keep_awake.target_url({"KEEP_AWAKE": "1"}))

    def test_uses_the_public_address(self):
        """`localhost`를 두드리면 Render가 세는 '들어온 요청'이 아니다."""
        self.assertEqual(keep_awake.target_url(RENDER), "https://example.onrender.com/")


class LoopTests(unittest.TestCase):
    def test_interval_is_inside_the_idle_limit(self):
        """한 번 실패해도(응답을 끝까지 기다리고) 다음 것이 15분 안에 닿아야 한다."""
        gap = 2 * (keep_awake.INTERVAL_SEC + keep_awake.PING_TIMEOUT_SEC)
        self.assertLess(gap, 15 * 60)

    def test_a_failed_ping_does_not_stop_the_loop(self):
        seen, lines, naps = [], [], []

        def ping(url):
            seen.append(url)
            if len(seen) == 1:
                raise OSError("일시 장애")

        def sleep(sec):
            naps.append(sec)
            if len(naps) > 3:
                raise StopIteration        # 시험을 끝내는 자리

        with self.assertRaises(StopIteration):
            keep_awake.run("https://x/", ping=ping, sleep=sleep, log=lines.append)

        self.assertEqual(seen, ["https://x/"] * 3)
        self.assertEqual(naps, [keep_awake.INTERVAL_SEC] * 4)
        self.assertEqual(len(lines), 1)     # 실패만 남긴다
        lines[0].encode("cp949")            # 윈도우 콘솔에서도 죽지 않는다

    def test_start_does_nothing_when_off(self):
        self.assertIsNone(keep_awake.start({}))


class BlueprintTests(unittest.TestCase):
    def test_render_yaml_is_free_and_keeps_awake(self):
        """무료 요금제와 '잠들지 않기'는 한 벌이다 — 한쪽만 되돌리면 조용히 나빠진다."""
        from pathlib import Path
        text = (Path(__file__).resolve().parents[1] / "render.yaml").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^\s*plan:\s*free\s*$")
        self.assertRegex(text, r'(?m)^\s*- key: KEEP_AWAKE\n\s*value: "1"\s*$')


if __name__ == "__main__":
    unittest.main()
