"""화면이 부르는 파일이 실제로 있는지 — 파일을 지우고 화면에서 빼먹으면 콘솔에만 404가 뜬다."""
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


class PageAssetTests(unittest.TestCase):
    def test_every_asset_a_page_asks_for_exists(self):
        missing = [f"{page.name} → {ref}"
                   for page in WEB.glob("*.html") if not page.name.startswith("preview-")
                   for ref in re.findall(r'(?:src|href)="(assets/[^"?#]+)', page.read_text(encoding="utf-8"))
                   if not (WEB / ref).is_file()]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
