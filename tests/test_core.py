import datetime as dt
import unittest
from zoneinfo import ZoneInfo

from utmn_parser.config import Config, Period
from utmn_parser.dates import date_from_url, parse_date
from utmn_parser.dedup import assign_duplicates, text_hash
from utmn_parser.extract import Extractor
from utmn_parser.labeling import WeakLabeler, mention_context
from utmn_parser.relevance import RelevanceMatcher

TZ = "Asia/Yekaterinburg"
REF = dt.datetime(2026, 11, 9, 21, 0, tzinfo=ZoneInfo(TZ))
CFG = Config()


class TestDates(unittest.TestCase):
    def test_formats(self):
        cases = {
            "2026-11-09T07:37:08.000Z": (2026, 11, 9, 12, 37),
            "2026-10-30 11:36:17": (2026, 10, 30, 11, 36),
            "02.11.2026 16:47:15": (2026, 11, 2, 16, 47),
            "2 ноября, 17:31": (2026, 11, 2, 17, 31),
            "30 Октября, 09:24": (2026, 10, 30, 9, 24),
            "Образование, 21:08, 20 октября 2026, Регина": (2026, 10, 20, 21, 8),
            "17 сентября 2026": (2026, 9, 17, 0, 0),
            "15 декабря": (2025, 12, 15, 0, 0),   # без года и «в будущем» → прошлый год
            "Сегодня, 12:30": (2026, 11, 9, 12, 30),
        }
        for s, exp in cases.items():
            d = parse_date(s, TZ, REF)
            self.assertIsNotNone(d, s)
            self.assertEqual((d.year, d.month, d.day, d.hour, d.minute), exp, s)
            self.assertIsNotNone(d.tzinfo)

    def test_url_date(self):
        self.assertEqual(date_from_url("https://tyumen.one/novosti/2026/10/29/x/", r"/novosti/(\d{4})/(\d{2})/(\d{2})/"),
                         dt.date(2026, 10, 29))

    def test_period(self):
        p = Period(dt.date(2026, 10, 9), dt.date(2026, 11, 9))
        self.assertTrue(p.contains(dt.date(2026, 10, 9)))
        self.assertFalse(p.contains(dt.date(2026, 10, 8)))
        self.assertTrue(p.contains(dt.date(2026, 10, 8), margin_days=1))
        self.assertEqual(p.months(), [(2026, 10), (2026, 11)])


class TestRelevance(unittest.TestCase):
    m = RelevanceMatcher(CFG.keywords)

    def test_positive(self):
        for t in ["Студенты ТюмГУ победили", "в Тюменском государственном университете открыли центр",
                  "Тюменский госуниверситет", "Ректор Иван Романчук рассказал о вузе",
                  "в Тобольском педагогическом институте им. Менделеева"]:
            self.assertTrue(self.m.match("", "", t).relevant, t)

    def test_negative(self):
        for t in ["Тюменский государственный медицинский университет", "Тюменский индустриальный университет",
                  "ТюмГМУ провёл конференцию", "Институт химии в Москве"]:
            self.assertFalse(self.m.match("", "", t).relevant, t)

    def test_institute_needs_context(self):
        # уникальное название ТюмГУ + Тюмень → релевантно
        self.assertTrue(self.m.match("", "", "X-BIO ведёт набор. Тюмень").relevant)
        # общие названия без явного ТюмГУ → нет (МФТИ, институты в других вузах)
        self.assertFalse(self.m.match("", "", "Институт химии ведёт набор в Тюмени").relevant)
        self.assertFalse(self.m.match("", "", "Хакатон в Тюмени провёл Московский физико-технический институт").relevant)
        # общее название рядом с ТюмГУ — учитывается в matched_keywords
        r = self.m.match("", "", "В Институте химии ТюмГУ открыли лабораторию")
        self.assertIn("Институты ТюмГУ (общие названия)", r.labels)

    def test_prominence(self):
        r = self.m.match("ТюмГУ вошёл в рейтинг", "", "Текст без упоминаний.", "Текст без упоминаний.")
        self.assertEqual(r.prominence, "title")


class TestLabeling(unittest.TestCase):
    lab = WeakLabeler(CFG.taxonomy)

    def test_topics(self):
        r = self.lab.topics_for("ТюмГУ вошёл в топ-10 рейтинга вузов", "", "", "")
        self.assertEqual(r.candidates[0], "рейтинги и достижения")
        r = self.lab.topics_for("Абитуриенты ТюмГУ", "Приёмная кампания стартовала, бюджетные места", "", "")
        self.assertIn("приёмная кампания", r.candidates)
        self.assertEqual(self.lab.topics_for("Погода", "", "", "").candidates, ["прочее"])

    def test_sentiment(self):
        self.assertEqual(self.lab.sentiment_for("Студенты ТюмГУ победили и стали лауреатами премии", "", "").label,
                         "positive")
        self.assertEqual(self.lab.sentiment_for("Сотрудника ТюмГУ задержали по уголовному делу о взятке", "", "").label,
                         "negative")
        self.assertEqual(self.lab.sentiment_for("В ТюмГУ прошла лекция", "", "").label, "neutral")
        # «судя по всему» не должно считаться «судом»
        self.assertEqual(self.lab.sentiment_for("Судя по всему, в ТюмГУ прошла лекция", "", "").label, "neutral")

    def test_context(self):
        text = "Первое предложение. В ТюмГУ открыли центр. Третье. Четвёртое."
        i = text.index("ТюмГУ")
        ctx = mention_context(text, [(i, i + 5)], window=0)
        self.assertEqual(ctx, "В ТюмГУ открыли центр.")


class TestDedup(unittest.TestCase):
    def test_groups(self):
        base = "Тюменский государственный университет открыл новую лабораторию генетики. " * 3
        recs = [
            {"id": "a", "source": "s1", "text": base},
            {"id": "b", "source": "s2", "text": base.upper() + " "},
            {"id": "c", "source": "s2", "text": base + " Дополнительный абзац про планы на следующий год."},
            {"id": "d", "source": "s3", "text": "Совершенно другая новость про погоду в Тюмени и снег на дорогах."},
        ]
        info = assign_duplicates(recs)
        self.assertEqual(recs[0]["text_hash"], recs[1]["text_hash"])
        self.assertEqual(recs[0]["dup_group"], "a")
        self.assertEqual(recs[2]["dup_group"], "a")
        self.assertEqual(recs[3]["dup_group"], "d")
        self.assertEqual(recs[0]["dup_group_size"], 3)
        self.assertTrue(recs[0]["is_dup_canonical"])
        self.assertEqual(info["cross_source_groups"], 1)
        self.assertEqual(len(text_hash("x")), 40)
        self.assertEqual(recs[0]["similar_articles"][0]["kind"], "copy")

    def test_same_event(self):
        recs = [
            {"id": "a", "source": "s1", "published_at": "2026-10-21T10:00:00+05:00",
             "title": "Иван Романчук покидает пост ректора ТюмГУ",
             "text": "Ректор ТюмГУ Иван Романчук покидает должность. Решение озвучено по итогам заседания "
                     "учёного совета. Временно исполнять обязанности ректора будет Евгений Голубев."},
            {"id": "b", "source": "s2", "published_at": "2026-10-21T15:00:00+05:00",
             "title": "Ректор ТюмГУ Иван Романчук покинул должность",
             "text": "Иван Романчук покидает пост ректора, такое решение озвучено после заседания учёного совета. "
                     "Исполнять обязанности временно будет Евгений Голубев, руководивший Технопарком."},
            {"id": "c", "source": "s3", "published_at": "2026-10-21T12:00:00+05:00",
             "title": "В Тюмени выпал снег", "text": "Синоптики предупредили о гололёде на дорогах и снегопаде в выходные дни."},
        ]
        info = assign_duplicates(recs)
        self.assertEqual(recs[1]["dup_group"], "a")
        self.assertEqual(recs[1]["similar_articles"][0]["kind"], "same_event")
        self.assertEqual(recs[2]["dup_group_size"], 1)
        self.assertEqual(info["same_event_pairs"], 1)


class TestExtract(unittest.TestCase):
    def test_vsluh_like(self):
        html = """<html><head><title>T | Вслух.ru</title>
        <script type="application/ld+json">{"@type":"NewsArticle","headline":"Заголовок","datePublished":"02.11.2026 16:47:15",
        "author":[{"@type":"Person","name":"Вслух.ру"}]}</script></head><body>
        <h1 class="bread__title">Заголовок новости</h1><div class="post"><div class="post__date">2 ноября, 16:47</div>
        <h2 class="post__anons">Анонс новости.</h2>
        <div class="post__text"><p>Первый абзац новости про ТюмГУ. Студенты университета представили результаты учебного проекта на открытом семинаре кафедры и ответили на вопросы участников.</p>
        <p>Второй абзац с <a href="#">ссылкой</a> внутри. Организаторы опубликовали программу встречи и материалы докладов, чтобы участники могли обсудить их на следующем занятии.</p>
        <p>Подписывайтесь на наш Telegram-канал</p></div></div></body></html>"""
        x = Extractor(CFG.sources["vsluh"], CFG.extract).extract(html, "https://vsluh.ru/novosti/a/b_1/", REF)
        self.assertEqual(x.title, "Заголовок новости")
        self.assertEqual(x.subtitle, "Анонс новости.")
        self.assertEqual(x.published_at.date(), dt.date(2026, 11, 2))
        self.assertIsNone(x.author)  # «Вслух.ру» — не автор
        self.assertTrue(x.lead.startswith("Первый абзац"))
        self.assertEqual(len(x.paragraphs), 2)
        self.assertIn("ссылкой внутри", x.text)


if __name__ == "__main__":
    unittest.main()
