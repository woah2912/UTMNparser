"""Standalone dashboard and HTTP API."""
import argparse
import datetime as dt
import logging
import os
import sqlite3
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .staff import period_bounds, staff_router
from .store import Store, UNIVERSITY, UnknownObject


DEFAULT_DATABASE = 'data/monitoring.sqlite3'
DASHBOARD = Path(__file__).with_name('dashboard.html')
ARTICLE_SUMMARY_FIELDS = (
    'id', 'title', 'source', 'source_name', 'published_at', 'lead', 'url',
    'sentiment', 'topic_candidates', 'review_state', 'sentiment_prediction',
)
PAGINATION_ERROR = 'page >= 1, page_size от 1 до 100'
Sentiment = Literal['positive', 'neutral', 'negative']
Review = Literal['', 'needs_review', 'predicted', 'confirmed', 'pending']
log = logging.getLogger('backend')


class SentimentReview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sentiment: Sentiment
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    previous_sentiment: Sentiment | None


def _can_review(request: Request) -> bool:
    origin = request.headers.get('origin')
    expected = f'{request.url.scheme}://{request.url.netloc}'
    return request.url.hostname in {'localhost', '127.0.0.1', '::1'} and (origin is None or origin == expected)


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
    async def validation_error(_request: Request, exc: RequestValidationError):
        if any(err['loc'][-1] in ('page', 'page_size') for err in exc.errors()):
            message = PAGINATION_ERROR
        else:
            message = 'Проверьте значения фильтров или ручной оценки.'
        return JSONResponse({'error': message}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):
        message = 'Не найдено' if exc.status_code == 404 and exc.detail == 'Not Found' else exc.detail
        return JSONResponse({'error': message}, status_code=exc.status_code, headers=exc.headers)

    @app.get('/', response_class=HTMLResponse, include_in_schema=False)
    def dashboard():
        return FileResponse(DASHBOARD, media_type='text/html')

    app.include_router(staff_router(database, _can_review))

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
        review: Review = '',
        sentiment: Literal['', 'positive', 'neutral', 'negative'] = '',
        date_from: Annotated[dt.date | None, Query(alias='from')] = None,
        date_to: Annotated[dt.date | None, Query(alias='to')] = None,
    ):
        if (page - 1) * page_size > 2**63 - 1:
            raise HTTPException(status_code=400, detail=PAGINATION_ERROR)
        start, end = period_bounds(date_from, date_to)
        data = database.search(q[:500], source, page, page_size, review=review, sentiment=sentiment,
                               published_from=start, published_before=end)
        data['items'] = [
            {field: record.get(field) for field in ARTICLE_SUMMARY_FIELDS}
            for record in data['items']
        ]
        return data

    @app.get('/api/articles/{article_id:path}', responses={
        404: {'description': 'Статья не найдена'},
        503: {'description': 'База недоступна'},
    })
    def article(article_id: str, request: Request, object_id: str = ''):
        try:
            record = database.get(article_id, object_id)
        except UnknownObject:
            raise HTTPException(status_code=404, detail='Объект мониторинга не найден.') from None
        if record is None:
            raise HTTPException(status_code=404, detail='Статья не найдена')
        record['can_review'] = object_id in ('', UNIVERSITY) and _can_review(request)
        return record

    @app.put('/api/articles/{article_id}/sentiment')
    def save_sentiment(article_id: str, review: SentimentReview, request: Request):
        if not _can_review(request):
            raise HTTPException(status_code=403, detail='Ручная оценка доступна с локального дашборда.')
        result = database.set_sentiment(article_id, review.sentiment, review.revision, review.previous_sentiment)
        if result == 'missing':
            raise HTTPException(status_code=404, detail='Статья не найдена')
        if result == 'changed':
            raise HTTPException(status_code=409, detail='Статья или оценка изменилась. Откройте карточку заново.')
        return {'sentiment': review.sentiment, 'review_state': 'confirmed'}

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
