import json
import logging
from curl_cffi import requests as cffi_requests
from urllib.parse import quote

log = logging.getLogger("utmn.rg_api")

class RgApiFetcher:
    def __init__(self):
        # Создаем сессию с имитацией Chrome
        self.session = cffi_requests.Session(impersonate="chrome120")
        self.base_url = "https://apifilter.rg.ru/filter"
        
        # Базовый запрос (мы будем менять в нем offset)
        self.base_query = {
            "itemSelections": {
                "rubric": {"url": "/region/urfo/tumenobl/tumen"},
                "size": 25,
                "priority": 20,
                "fields": [
                    "id", "url", "custom_fields", "images", "link_title", "has_photo",
                    "has_video", "title", "announce", "sub_title", "is_title_priority",
                    "alternate_title", "sub_title_as_link_title", "tags", "label",
                    "is_adv", "rubrics", "sujets", "publish_at", "source_type",
                    "is_sport", "is_rodina", "fascicles"
                ]
            }
        }

    def get_page(self, offset=None):
        """Запрашивает одну страницу новостей. Если offset=None, запрашивает первую."""
        query = json.loads(json.dumps(self.base_query)) # Копируем словарь
        
        if offset:
            query["itemSelections"]["offset"] = offset
            
        # Кодируем JSON в строку URL
        query_str = json.dumps(query, ensure_ascii=False, separators=(',', ':'))
        encoded_query = quote(query_str)
        
        url = f"{self.base_url}?query={encoded_query}"
        
        try:
            response = self.session.get(url, timeout=15)
            response.raise_for_status()
            
            # --- ОТЛАДКА: Сохраняем сырой ответ в файл ---
            with open("rg_api_response.json", "w", encoding="utf-8") as f:
                f.write(response.text)
            log.info("Сырой ответ API сохранен в rg_api_response.json")
            # ---------------------------------------------
            
            return response.json()
        except Exception as e:
            log.error("Ошибка запроса к API rg.ru: %s", e)
            return None

    def get_all_articles(self, max_pages=150):
        """Собирает все статьи, листая страницы через offset."""
        all_articles = []
        offset = None
        
        for page in range(max_pages):
            log.info("Запрос к API rg.ru, страница %d (собрано %d)...", page + 1, len(all_articles))
            data = self.get_page(offset)
            
            if not data:
                log.warning("Пустой ответ от API, останавливаемся.")
                break
                
            try:
                # ИЗМЕНЕНО: Теперь мы знаем точный путь к статьям
                hits = data.get("itemSelections", {}).get("hits", [])
            except AttributeError:
                log.error("Не удалось найти список статей в ответе. Ответ: %s", str(data)[:500])
                break
                
            if not hits:
                log.info("Статьи закончились.")
                break
                
            for hit in hits:
                source = hit.get("_source", {})
                url_path = source.get("url")
                if url_path:
                    full_url = f"https://rg.ru{url_path}"
                    all_articles.append({
                        "url": full_url,
                        "title": source.get("title") or source.get("link_title"),
                        "publish_at": source.get("publish_at")
                    })
            
            # Берем offset из последней статьи (поле sort)
            if hits:
                last_hit = hits[-1]
                # offset — это первое значение из массива sort
                sort_val = last_hit.get("sort", [])
                if sort_val:
                    offset = sort_val[0]
                else:
                    # Если sort нет, пробуем взять publish_at
                    offset = last_hit.get("_source", {}).get("publish_at")
                
                if not offset:
                    log.warning("Не удалось найти offset для следующей страницы, останавливаемся.")
                    break
            else:
                break
                
        return all_articles