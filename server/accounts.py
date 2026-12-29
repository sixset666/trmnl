"""Профили без пароля: изоляция по случайному ключу, а не по переданному имени."""

import hashlib
from contextlib import contextmanager
from pathlib import Path
import secrets
import sqlite3
import uuid


class Accounts:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "profiles.sqlite3"
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE, device_token TEXT NOT NULL UNIQUE
            )""")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def public(user):
        return {"id": user["id"], "name": user["name"]}

    def create(self, name: str):
        name = name.strip()
        if not 1 <= len(name) <= 64:
            raise ValueError("Название профиля должно содержать от 1 до 64 символов")
        token = secrets.token_urlsafe(32)
        user = {"id": uuid.uuid4().hex, "name": name,
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                "device_token": secrets.token_urlsafe(32)}
        with self.connect() as db:
            db.execute("INSERT INTO profiles VALUES (:id,:name,:token_hash,:device_token)", user)
        return user, token

    def authenticate(self, token: str, *, device=False):
        if not token or len(token) > 256:
            return None
        with self.connect() as db:
            column = "device_token" if device else "token_hash"
            value = token if device else hashlib.sha256(token.encode()).hexdigest()
            user = db.execute(f"SELECT * FROM profiles WHERE {column}=?", (value,)).fetchone()
        return dict(user) if user else None
