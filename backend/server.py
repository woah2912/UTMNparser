"""Standalone dashboard and read-only HTTP API; no parser imports or collection jobs."""
import argparse
import json
import logging
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .store import Store


def make_server(database, host='127.0.0.1', port=8000, scheduler=None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.handle_get()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except sqlite3.OperationalError:
                logging.getLogger('backend').exception('База пока недоступна')
                self.reply(503, {'error': 'База пока недоступна. Проверьте запуск парсера и путь к SQLite.'})
            except Exception:
                logging.getLogger('backend').exception('Ошибка HTTP')
                self.reply(500, {'error': 'Внутренняя ошибка сервера'})

        def reply(self, status, data, mime='application/json; charset=utf-8'):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def handle_get(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if url.path == '/':
                return self.reply(200, Path(__file__).with_name('dashboard.html').read_bytes(), 'text/html; charset=utf-8')
            if url.path in ('/api/status', '/health'):
                data = database.status()
                if scheduler:
                    data['scheduler'] = scheduler.status()
                return self.reply(200, data)
            if url.path == '/api/articles':
                try:
                    page = int(params.get('page', ['1'])[0])
                    size = int(params.get('page_size', ['25'])[0])
                    if page < 1 or not 1 <= size <= 100:
                        raise ValueError()
                except ValueError:
                    return self.reply(400, {'error': 'page >= 1, page_size от 1 до 100'})
                data = database.search(params.get('q', [''])[0][:500], params.get('source', [''])[0], page, size)
                data['items'] = [{k: r.get(k) for k in ('id', 'title', 'source', 'source_name', 'published_at',
                                'lead', 'url', 'sentiment', 'sentiment_candidate', 'topic_candidates')} for r in data['items']]
                return self.reply(200, data)
            if url.path.startswith('/api/articles/'):
                article = database.get(unquote(url.path[len('/api/articles/'):]))
                return self.reply(200 if article else 404, article or {'error': 'Статья не найдена'})
            return self.reply(404, {'error': 'Не найдено'})

        def log_message(self, fmt, *args):
            logging.getLogger('backend').debug(fmt, *args)

    return ThreadingHTTPServer((host, port), Handler)


def main():
    p = argparse.ArgumentParser(description='Отдельный бэкенд медиамониторинга')
    p.add_argument('--database', default=os.environ.get('UTMN_DATABASE', 'data/monitoring.sqlite3'))
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8000)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    server = make_server(Store(args.database), args.host, args.port)
    print(f'Дашборд: http://{args.host}:{server.server_port}', flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
