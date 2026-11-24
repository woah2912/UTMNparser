"""Standalone dashboard and read-only HTTP API."""
import argparse
import logging
import os
import sqlite3
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .store import Store


DEFAULT_DATABASE = 'data/monitoring.sqlite3'
DASHBOARD = Path(__file__).with_name('dashboard.html')
ARTICLE_SUMMARY_FIELDS = (
    'id', 'title', 'source', 'source_name', 'published_at', 'lead', 'url',
    'sentiment', 'sentiment_candidate', 'topic_candidates',
)
PAGINATION_ERROR = 'page >= 1, page_size от 1 до 100'
log = logging.getLogger('backend')


def create_app(database: Store | None = None, scheduler=None) -> FastAPI:
    if database is None:
        database = Store(os.environ.get('UTMN_DATABASE', DEFAULT_DATABASE))
    app = FastAPI(title='Медиамониторинг ТюмГУ', redirect_slashes=False)

    @app.middleware('http')
    async def preserve_response_headers(request: Request, call_next):
        try:
            response = await call_next(request)
        except sqlite3.OperationalError:
            log.exception('База пока недоступна')
            response = JSONResponse(
                {'error': 'База пока недоступна. Проверьте запуск парсера и путь к SQLite.'},
                status_code=503,
            )
        except Exception:
            log.exception('Ошибка HTTP')
            response = JSONResponse({'error': 'Внутренняя ошибка сервера'}, status_code=500)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError):
        return JSONResponse({'error': PAGINATION_ERROR}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):
        message = 'Не найдено' if exc.status_code == 404 and exc.detail == 'Not Found' else exc.detail
        return JSONResponse({'error': message}, status_code=exc.status_code, headers=exc.headers)

    @app.get('/', response_class=HTMLResponse, include_in_schema=False)
    def dashboard():
        return FileResponse(DASHBOARD, media_type='text/html')

    @app.get('/health', responses={503: {'description': 'База недоступна'}})
    @app.get('/api/status', responses={503: {'description': 'База недоступна'}})
    def status():
        data = database.status()
        if scheduler is not None:
            data['scheduler'] = scheduler.status()
        return data

    @app.get('/api/articles', responses={
        400: {'description': 'Недопустимые параметры пагинации'},
        '4XX': {'description': 'Ошибка запроса'},
        503: {'description': 'База недоступна'},
    })
    def articles(
        q: str = '',
        source: str = '',
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    ):
        if (page - 1) * page_size > 2**63 - 1:
            raise HTTPException(status_code=400, detail=PAGINATION_ERROR)
        data = database.search(q[:500], source, page, page_size)
        data['items'] = [
            {field: record.get(field) for field in ARTICLE_SUMMARY_FIELDS}
            for record in data['items']
        ]
        return data

    @app.get('/api/articles/{article_id:path}', responses={
        404: {'description': 'Статья не найдена'},
        503: {'description': 'База недоступна'},
    })
    def article(article_id: str):
        record = database.get(article_id)
        if record is None:
            raise HTTPException(status_code=404, detail='Статья не найдена')
        return record

    return app


app = create_app()


def main():
    parser = argparse.ArgumentParser(description='Отдельный бэкенд медиамониторинга')
    parser.add_argument('--database', default=os.environ.get('UTMN_DATABASE', DEFAULT_DATABASE))
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(create_app(Store(args.database)), host=args.host, port=args.port)


if __name__ == '__main__':
    main()
