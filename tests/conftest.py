import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

# Set before app is imported, so that tests never use the values of a real .env
os.environ.update(
    CONNECTION_URI="mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=100",
    LOG_URL="https://logs.test/",
    DISCORD_CLIENT_ID="1",
    DISCORD_CLIENT_SECRET="secret",
    SECRET_KEY="test-key",
)

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

import app as app_module


def matches(doc, query):
    """The Mongo query operators that the app uses."""

    def compare(value, op, arg):
        if op == "$in":
            return value in arg
        if op == "$regex":
            return re.search(arg, value, re.IGNORECASE)
        if op == "$options":
            return arg == "i"
        # Mongo never matches a range of a different type
        if isinstance(value, datetime) and isinstance(arg, datetime):
            value, arg = value.replace(tzinfo=None), arg.replace(tzinfo=None)
        elif type(value) is not type(arg):
            return False
        return value >= arg if op == "$gte" else value < arg

    for key, condition in query.items():
        if key == "$or":
            if not any(matches(doc, q) for q in condition):
                return False
            continue
        value = doc
        for part in key.split("."):
            value = value.get(part) if value else None
        if isinstance(condition, dict):
            if not all(compare(value, op, arg) for op, arg in condition.items()):
                return False
        elif value != condition:
            return False
    return True


class Cursor:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, keys):
        for key, direction in reversed(keys):
            self.docs = sorted(self.docs, key=lambda d: d[key], reverse=direction < 0)
        return self

    def skip(self, count):
        self.docs = self.docs[count:]
        return self

    def limit(self, count):
        self.docs = self.docs[:count]
        return self

    async def to_list(self, length):
        return self.docs[:length]

    async def __aiter__(self):
        for doc in self.docs:
            yield doc


class Collection:
    """The small part of a Mongo collection that the app uses."""

    def __init__(self, *docs):
        self.docs = list(docs)

    def find(self, query=None, projection=None):
        hidden = {k for k, v in (projection or {}).items() if not v}
        return Cursor(
            [
                {k: v for k, v in doc.items() if k not in hidden}
                for doc in self.docs
                if matches(doc, query or {})
            ]
        )

    async def count_documents(self, query):
        return len(self.find(query).docs)

    async def find_one(self, query):
        return next(iter(self.find(query).docs), None)

    async def find_one_and_update(self, query, update, upsert, return_document):
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                doc.update(update["$set"])
                return doc
        if upsert:
            self.docs.append({"_id": ObjectId(), **update["$set"]})
            return self.docs[-1]


class Discord:
    """Fake Discord client. Guilds: {guild_id: (permissions, [role_ids])}"""

    def __init__(self, guilds=None, **user):
        self.guilds = guilds or {}
        self.user = {
            "id": "77",
            "username": "mod",
            "avatar": "abc",
            "discriminator": "0",
            "global_name": "Mod",
            **user,
        }
        self.overrides = {}

    def get_authorize_url(self, **params):
        self.params = params
        return "https://discord.test/authorize"

    async def get_access_token(self, code, redirect_uri):
        return "token", {}

    async def request(self, method, path):
        if path in self.overrides:
            return self.overrides[path]
        if path == "users/@me":
            return self.user
        if path == "users/@me/guilds":
            return [
                {"id": str(g), "name": f"guild {g}", "permissions": str(perms)}
                for g, (perms, _) in self.guilds.items()
            ]
        guild_id = int(path.split("/")[3])
        return {"user": self.user, "roles": self.guilds[guild_id][1]}


PERSON = {
    "id": 5,
    "name": "bob",
    "discriminator": "0",
    "avatar_url": "https://cdn.discordapp.com/avatars/5/a.png",
    "mod": False,
}


def make_log(key, guild_id, content="hello", **extra):
    now = datetime(2024, 1, 1)
    return {
        "_id": key,
        "key": key,
        "open": False,
        "created_at": now,
        "closed_at": now,
        "channel_id": 1,
        "guild_id": str(guild_id),
        "bot_id": 9,
        "recipient": PERSON,
        "creator": PERSON,
        "closer": PERSON,
        "messages": [
            {
                "timestamp": now,
                "message_id": 1,
                "author": PERSON,
                "content": content,
                "type": "thread_message",
                "attachments": [],
            }
        ],
        **extra,
    }


def make_guild(guild_id, **extra):
    return {
        "id": guild_id,
        "name": f"guild {guild_id}",
        "icon": "icon",
        "channels": [],
        "roles": [],
        "bot_ids": [9],
        **extra,
    }


@pytest.fixture
def db(monkeypatch):
    class DB:
        logs = Collection(make_log("log1", 1), make_log("log2", 2))
        cache = Collection(make_guild(1), make_guild(2))
        config = Collection({"bot_id": 9, "level_permissions": {"MODERATOR": ["50"]}})
        users = Collection()

    for name in ("logs", "cache", "config", "users"):
        monkeypatch.setattr(app_module, name, getattr(DB, name))
    return DB


@pytest.fixture
def client(db):
    # Without "with", the lifespan does not run and nothing connects to Mongo
    return TestClient(
        app_module.app, base_url="https://logs.test", follow_redirects=False
    )


@pytest.fixture
def login(client, monkeypatch):
    def _login(discord):
        monkeypatch.setattr(app_module, "make_discord_session", lambda: discord)
        client.get("/login")
        return client.get(
            "/login", params={"code": "x", "state": discord.params["state"]}
        )

    return _login
