"""Login, session cookies and role checks for the local staff application."""
import hashlib
import secrets
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request, Response
from pydantic import SecretStr

from .contracts import ChangePassword, EditUser, Login, NewUser, Session, Setup, User
from .database import connect

COOKIE = "utmn_session"
SESSION_SECONDS = 12 * 60 * 60


def hash_password(password: SecretStr, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.get_secret_value().encode(), salt=salt, n=32768, r=8, p=3,
                         maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt-v1${salt.hex()}${key.hex()}"


def matches(password, stored):
    salt = bytes.fromhex(stored.split("$")[1]) if stored else None
    candidate = hash_password(password, salt)
    return bool(stored) and secrets.compare_digest(candidate, stored)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session_user(db, request):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    row = db.execute("""
        SELECT id, name, username, role, active, last_login FROM users
        WHERE active=1 AND session_hash=? AND session_expires>?
    """, (digest(token), int(time.time()))).fetchone()
    return User(**row) if row else None


def require_user(request: Request) -> User:
    with connect(request.app.state.path) as db:
        user = session_user(db, request)
    if not user:
        raise HTTPException(401, "Войдите в систему")
    return user


def require_admin(db, request):
    user = session_user(db, request)
    if not user:
        raise HTTPException(401, "Войдите в систему")
    if user.role != "admin":
        raise HTTPException(403, "Требуются права администратора")
    return user


def issue_session(db, request, response, user_id):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("UPDATE users SET session_hash=?,session_expires=?,last_login=? WHERE id=?",
               (digest(token), now + SESSION_SECONDS, now, user_id))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=request.url.scheme == "https", samesite="strict")
    return get_user(db, user_id)


def get_user(db, user_id):
    row = db.execute("SELECT id,name,username,role,active,last_login FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Пользователь не найден")
    return User(**row)


def insert_user(db, data, role, password_hash):
    row = db.execute("""
        INSERT INTO users (username,name,role,password_hash) VALUES (?,?,?,?)
        ON CONFLICT(username) DO NOTHING RETURNING id
    """, (data.username.lower(), data.name, role, password_hash)).fetchone()
    if not row:
        raise HTTPException(409, "Этот логин уже занят")
    return row[0]


_attempts = defaultdict(deque)
_attempt_lock = Lock()


def limit_attempts(request: Request):
    now = time.monotonic()
    host = request.client.host if request.client else "local"
    with _attempt_lock:
        attempts = _attempts[host]
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 12:
            raise HTTPException(429, "Слишком много попыток. Попробуйте через минуту.")
        attempts.append(now)


def status(request: Request) -> Session:
    with connect(request.app.state.path) as db:
        return Session(user=session_user(db, request), setup=not db.execute("SELECT 1 FROM users LIMIT 1").fetchone())


def setup(data: Setup, request: Request, response: Response) -> User:
    with connect(request.app.state.path, write=True) as db:
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise HTTPException(409, "Администратор уже создан. Обновите страницу для входа.")
        user_id = insert_user(db, data, "admin", hash_password(data.password))
        return issue_session(db, request, response, user_id)


def login(data: Login, request: Request, response: Response) -> User:
    limit_attempts(request)
    with connect(request.app.state.path) as db:
        row = db.execute("SELECT id,password_hash FROM users WHERE username=? AND active=1",
                         (data.username,)).fetchone()
    denied = HTTPException(401, "Проверьте логин и пароль или обратитесь к администратору")
    if not matches(data.password, row["password_hash"] if row else None):
        raise denied
    with connect(request.app.state.path, write=True) as db:
        if not db.execute("SELECT 1 FROM users WHERE id=? AND password_hash=? AND active=1", tuple(row)).fetchone():
            raise denied
        return issue_session(db, request, response, row["id"])


def logout(request: Request, response: Response):
    with connect(request.app.state.path, write=True) as db:
        db.execute("UPDATE users SET session_hash=NULL,session_expires=NULL WHERE session_hash=?",
                   (digest(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE, httponly=True, samesite="strict")


def change_password(data: ChangePassword, request: Request, response: Response) -> User:
    user = require_user(request)
    limit_attempts(request)
    with connect(request.app.state.path) as db:
        stored = db.execute("SELECT password_hash FROM users WHERE id=?", (user.id,)).fetchone()[0]
    if not matches(data.current, stored):
        raise HTTPException(400, "Текущий пароль введён неверно")
    hashed = hash_password(data.password)
    with connect(request.app.state.path, write=True) as db:
        if not session_user(db, request):
            raise HTTPException(401, "Войдите в систему")
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, user.id))
        return issue_session(db, request, response, user.id)


def list_users(request: Request) -> list[User]:
    with connect(request.app.state.path) as db:
        require_admin(db, request)
        return [User(**row) for row in db.execute(
            "SELECT id,name,username,role,active,last_login FROM users ORDER BY id")]


def create_user(data: NewUser, request: Request) -> User:
    with connect(request.app.state.path, write=True) as db:
        require_admin(db, request)
        user_id = insert_user(db, data, data.role, hash_password(data.password))
        return get_user(db, user_id)


def edit_user(user_id: int, data: EditUser, request: Request) -> User:
    with connect(request.app.state.path, write=True) as db:
        actor = require_admin(db, request)
        if actor.id == user_id:
            raise HTTPException(409, "Изменять собственную роль и доступ запрещено")
        before = get_user(db, user_id)
        if data.password is None and (before.role, before.active) == (data.role, data.active):
            return before
        password = hash_password(data.password) if data.password is not None else None
        db.execute("""
            UPDATE users SET role=?,active=?,password_hash=coalesce(?,password_hash),
                session_hash=NULL,session_expires=NULL WHERE id=?
        """, (data.role, data.active, password, user_id))
        return get_user(db, user_id)
