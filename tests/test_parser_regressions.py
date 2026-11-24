import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from yaml.constructor import ConstructorError

from utmn_parser.config import Config, Period, load_yaml
from utmn_parser.config_schema import Sources
from utmn_parser.dedup import assign_duplicates
from utmn_parser.extract import Extractor
from utmn_parser.http import AntiBotDetected, HostLimiter, RobotsCache, RobotsDisallowed
from utmn_parser.pipeline import SourceRunner
from utmn_parser.render import JsFetcher


class ParserRegressions(unittest.TestCase):
    def test_duplicate_yaml_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.yaml"
            path.write_text("source:\n  enabled: true\n  enabled: false\n", encoding="utf8")
            with self.assertRaisesRegex(ConstructorError, "повтор ключа"):
                load_yaml(path)

    def test_source_without_entry_point_cannot_be_enabled(self):
        tass = dict(Config().sources["tass"], enabled=True, discovery={"method": "sitemap", "sitemaps": []})
        with self.assertRaisesRegex(ValueError, r"discovery.sitemaps"):
            Sources.model_validate({"sources": {"tass": tass}})

    def test_robots_does_not_treat_challenge_as_permission(self):
        cases = [
            (200, "text/html", b"<!doctype html><p>Checking your browser</p>", False),
            (200, "text/plain", b"User-agent: *\nDisallow: /private", True),
            (403, "text/plain", b"Forbidden", False),
            (404, "text/html", b"<html>Not found</html>", True),
        ]
        for status, mime, content, allowed in cases:
            with self.subTest(status=status, mime=mime):
                response = SimpleNamespace(status_code=status, headers={"content-type": mime}, content=content)
                robots = RobotsCache("TestBot", "TestBot", HostLimiter(), delay=0)
                with patch("utmn_parser.http.requests.get", return_value=response):
                    self.assertEqual(robots.allowed("https://example.org/article"), allowed)

    def test_js_checks_robots_before_starting_and_stops_on_challenge(self):
        url = "https://example.org/article"
        robots = Mock()
        robots.allowed.return_value = False
        robots.crawl_delay.return_value = None
        cfg = {"user_agent": "TestBot", "max_retries": 3, "default_delay": 0, "jitter": 0}
        fetcher = JsFetcher(cfg, {"wait_until": "load", "timeout_ms": 1000}, HostLimiter(), robots,
                            {"signatures": ["Checking your browser"]})
        try:
            with patch.object(fetcher, "_open_page") as start_browser:
                with self.assertRaises(RobotsDisallowed):
                    fetcher.get(url)
                start_browser.assert_not_called()

                robots.allowed.return_value = True
                page = start_browser.return_value
                page.url = url
                page.content.return_value = "<!doctype html><p>Checking your browser</p>"
                page.goto.return_value = SimpleNamespace(status=503)
                with self.assertRaises(AntiBotDetected):
                    fetcher.get(url)
                page.goto.assert_called_once_with(url, wait_until="load", timeout=1000)
                self.assertEqual(fetcher.stats["retries"], 0)
        finally:
            fetcher.close()

    def test_trafilatura_extracts_body_after_empty_selector(self):
        paragraph = (
            "Исследователи ТюмГУ завершили серию наблюдений за состоянием воды. "
            "Команда отбирала пробы в нескольких районах и сопоставила результаты лабораторных анализов. "
            "Подробности работы представлены на научном семинаре университета."
        )
        html = f"<html><body><header>Другие новости</header><article><p>{paragraph}</p></article></body></html>"
        extractor = Extractor({"extract": {"body_selector": ".absent"}}, {})
        article = extractor.extract(html, "https://example.org/news")
        self.assertEqual(article.body_method, "trafilatura")
        self.assertEqual(article.lead, paragraph)
        self.assertNotIn("Другие новости", article.text)

    def test_copy_detection_includes_distant_containment_and_exact_pairs(self):
        short = " ".join(f"общее{i}" for i in range(90))
        long = short + " " + " ".join(f"дополнение{i}" for i in range(360))
        records = [
            {"id": str(i), "source": "test", "text": body, "published_at": f"2026-01-{day:02d}"}
            for i, (body, day) in enumerate(((short, 1), (long, 12), (short, 24)))
        ]
        stats = assign_duplicates(records)
        self.assertEqual(stats["exact_pairs"], 1)
        self.assertEqual(stats["near_copy_pairs"], 2)
        self.assertEqual([r["dup_group_size"] for r in records], [3, 3, 3])

    def test_discovery_distinguishes_empty_and_failed(self):
        date = dt.date(2026, 11, 9)
        cfg = Config()
        with tempfile.TemporaryDirectory() as tmp:
            cfg.settings["output"].update(raw_dir=tmp, state_dir=tmp)
            for stats, status in [
                ({}, "no_candidates"),
                ({"sitemap1_page_errors": 1}, "incomplete_errors"),
                ({"pages_robots_blocked": 1}, "incomplete_robots"),
            ]:
                with self.subTest(status=status):
                    matcher = Mock()
                    runner = SourceRunner("ria", cfg, None, Period(date, date), matcher)
                    discovery = SimpleNamespace(stats=stats, candidates=lambda: iter(()))
                    with patch("utmn_parser.pipeline.make_discovery", return_value=discovery):
                        runner._crawl(None, None)
                    self.assertEqual(runner.info["status"], status)
