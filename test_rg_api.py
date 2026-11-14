import logging
from utmn_parser.rg_api import RgApiFetcher

logging.basicConfig(level=logging.INFO)

fetcher = RgApiFetcher()
articles = fetcher.get_all_articles(max_pages=2) # Проверим 2 страницы

print(f"\nСобрано статей: {len(articles)}")
for a in articles[:5]:
    print(f"- {a['publish_at']} | {a['title']} | {a['url']}")