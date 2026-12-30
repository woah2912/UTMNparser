"""Run Qwen after the database commit, outside the SQLite write lock."""
import logging
import os
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from utmn_nlp.sentiment import analyze_batch, analyze_role_batch

log = logging.getLogger("utmn.analysis")


@contextmanager
def local_server(port):
    """Reuse the user's server or temporarily start the installed Windows model."""
    host = os.getenv("UTMN_QWEN_HOST", "127.0.0.1")
    if os.name != "nt" or not os.getenv("LOCALAPPDATA"):
        yield
        return
    root = Path(os.environ["LOCALAPPDATA"]) / "UTMN-Qwen-Pilot"
    binary = root / "b13171" / "llama-server.exe"
    model = root / "Qwen3-8B-Q4_K_M.gguf"
    if host != "127.0.0.1" or not binary.is_file() or not model.is_file():
        yield
        return
    with socket.socket() as sock:
        sock.settimeout(1)
        running = sock.connect_ex((host, port)) == 0
    if running:
        yield
        return
    command = [str(binary), "-m", str(model), "--host", host, "--port", str(port),
               "--ctx-size", "16384", "--n-gpu-layers", "99", "--parallel", "1",
               "--flash-attn", "on", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
               "--reasoning", "off", "--no-webui", "--log-disable"]
    process = subprocess.Popen(command, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + 120
        with requests.Session() as session:
            session.trust_env = False
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    if session.get(f"http://{host}:{port}/health", timeout=2).ok:
                        break
                except requests.RequestException:
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError("Не удалось запустить локальную Qwen")
        yield
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def analyze_pending(database):
    """Run both queues in one model session, even if only one has pending work."""
    with database.connect() as db:
        db.execute("BEGIN")
        sentiments = db.execute("SELECT count(*) FROM articles WHERE sentiment IS NULL").fetchone()[0]
        roles = db.execute("""
            SELECT object_id, count(DISTINCT article_id)
            FROM mentions WHERE object_main_role IS NULL
            GROUP BY object_id ORDER BY object_id
        """).fetchall()
    if not sentiments and not roles:
        return
    try:
        port = int(os.getenv("UTMN_QWEN_PORT", "8081"))
        if not 1 <= port <= 65535:
            raise ValueError("Недопустимый порт Qwen")
        with local_server(port):
            if sentiments and analyze_batch(database, port, [], sentiments):
                log.warning("Остались статьи без тональности. Повтор при следующей сборке.")
            for object_id, count in roles:
                if analyze_role_batch(database, port, object_id, [], count):
                    log.warning("Не все роли объекта %s определены. Повтор при следующей сборке.", object_id)
    except (OSError, RuntimeError, ValueError):
        log.exception("Анализ публикаций отложен до следующей сборки")
