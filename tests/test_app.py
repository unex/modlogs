import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from conftest import Discord, make_guild, make_log

import app as app_module

MANAGE_GUILD = 32
ADMINISTRATOR = 8
MODERATOR = Discord({1: (0, ["50"])})


def test_secret_key_is_required():
    env = {k: v for k, v in os.environ.items() if k != "SECRET_KEY"}
    result = subprocess.run(
        [sys.executable, "-c", "import app"], env=env, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "SECRET_KEY" in result.stderr


# Login


def test_login_and_read_log(client, login):
    response = login(MODERATOR)
    assert (response.status_code, response.headers["location"]) == (307, "/")
    assert "log1" in client.get("/").text
    assert "hello" in client.get("/logs/log1").text


def test_login_returns_to_requested_page(client, login):
    response = client.get("/logs/log1")
    assert response.headers["location"].endswith("/login")
    assert login(MODERATOR).headers["location"] == "/logs/log1"


@pytest.mark.parametrize("params", [{}, {"state": ""}, {"state": "wrong"}, {"state": "é"}])
@pytest.mark.parametrize("started", [True, False])
def test_bad_state_is_rejected(client, monkeypatch, params, started):
    monkeypatch.setattr(app_module, "make_discord_session", lambda: MODERATOR)
    if started:
        client.get("/login")
    assert client.get("/login", params={"code": "x", **params}).status_code == 400


def test_state_works_once(client, login):
    login(MODERATOR)
    params = {"code": "x", "state": MODERATOR.params["state"]}
    assert client.get("/login", params=params).status_code == 400


def test_cancelled_login(client):
    response = client.get("/login?error=access_denied&state=x")
    assert response.status_code == 401
    assert "Try again" in response.text


def test_user_without_avatar_or_display_name(client, login):
    assert login(Discord({1: (0, ["50"])}, avatar=None, global_name=None)).status_code == 307
    assert "embed/avatars/" in client.get("/").text


def test_headers(client):
    response = client.get("/logs/log1")
    assert "secure" in response.headers["set-cookie"].lower()
    csp = response.headers["content-security-policy"]
    assert "unsafe" not in csp

    page = re.sub(r"<!--.*?-->", "", client.get("/logout").text, flags=re.DOTALL)
    scripts = re.findall(r'<script src="(https:[^"]+)"', page)
    assert len(scripts) == 3
    assert all(url in csp for url in scripts)


# Access


def granted(db, login, discord):
    login(discord)
    return db.users.docs[0]["guilds"] if db.users.docs else []


@pytest.mark.parametrize("permission", [MANAGE_GUILD, ADMINISTRATOR])
def test_guild_permission_only_counts_in_its_own_guild(client, db, login, permission):
    assert granted(db, login, Discord({1: (0, []), 2: (permission, [])})) == [2]
    assert client.get("/logs/log2").status_code == 200
    assert client.get("/logs/log1").status_code == 404


def test_configured_role_counts_in_all_guilds_of_the_bot(db, login):
    assert granted(db, login, Discord({1: (0, []), 2: (0, ["50"])})) == [1, 2]


def test_role_does_not_count_for_other_bots(db, login):
    db.cache.docs[0]["bot_ids"] = [10]
    db.config.docs.append({"bot_id": 10})
    assert granted(db, login, Discord({1: (0, []), 2: (0, ["50"])})) == [2]


@pytest.mark.parametrize("level", ["OWNER", "ADMINISTRATOR", "MODERATOR"])
def test_permission_levels(db, login, level):
    db.config.docs = [{"bot_id": 9, "level_permissions": {level: ["50"]}}]
    assert granted(db, login, MODERATOR) == [1]


def test_whitelisted_user(db, login):
    db.config.docs = [{"bot_id": 9, "oauth_whitelist": [77]}]
    assert granted(db, login, Discord({1: (0, [])})) == [1]


@pytest.mark.parametrize(
    "config",
    [{}, {"level_permissions": None, "oauth_whitelist": None}, {"level_permissions": {"OWNER": None}}],
)
def test_incomplete_config_grants_nothing(db, login, config):
    db.config.docs = [{"bot_id": 9, **config}]
    assert login(Discord({1: (0, ["50"])})).status_code == 401
    assert db.users.docs == []


def test_access_expires(client, db, login):
    login(MODERATOR)
    user = db.users.docs[0]
    # Mongo returns naive datetimes
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    user["access_checked_at"] = now - timedelta(hours=23)
    assert client.get("/logs/log1").status_code == 200

    user["access_checked_at"] = now - timedelta(hours=25)
    assert client.get("/logs/log1").status_code == 307

    del user["access_checked_at"]
    assert client.get("/logs/log1").status_code == 307


@pytest.mark.parametrize("guilds", [{}, {1: (0, [])}, {99: (MANAGE_GUILD, [])}])
def test_failed_login_revokes_old_access(client, db, login, guilds):
    login(MODERATOR)
    assert login(Discord(guilds)).status_code == 401
    assert db.users.docs[0]["guilds"] == []
    assert client.get("/logs/log1").status_code == 307


@pytest.mark.parametrize("path", ["users/@me", "users/@me/guilds", "users/@me/guilds/1/member"])
@pytest.mark.parametrize("error", [{"message": "rate limited", "retry_after": 1}, "<html>", None])
def test_discord_errors_grant_nothing(db, login, path, error):
    discord = Discord({1: (MANAGE_GUILD, ["50"])})
    discord.overrides[path] = error
    assert login(discord).status_code == 502
    assert db.users.docs == []


def test_left_guild_during_login(db, login):
    discord = Discord({1: (0, ["50"]), 2: (0, ["50"])})
    discord.overrides["users/@me/guilds/1/member"] = {"message": "Unknown Guild", "code": 10004}
    assert login(discord).status_code == 307


# Pages


def test_missing_and_forbidden_logs_look_the_same(client, login):
    login(MODERATOR)
    missing, forbidden = client.get("/logs/nope"), client.get("/logs/log2")
    assert missing.status_code == forbidden.status_code == 404
    assert missing.text == forbidden.text


def test_guild_missing_from_cache(client, db, login):
    login(MODERATOR)
    db.cache.docs = []
    assert "Unknown guild" in client.get("/").text
    assert "Unknown guild" in client.get("/logs/log1").text


def test_guild_without_icon(client, db, login):
    db.cache.docs = [make_guild(1, icon=None)]
    login(MODERATOR)
    for path in ("/", "/logs/log1"):
        page = client.get(path)
        assert page.status_code == 200
        assert "/icons/" not in page.text


def test_messages_are_escaped(client, db, login):
    evil = "`<img src=x onerror=alert(1)>`"
    db.logs.docs = [make_log("log1", 1, content=evil, close_message=evil)]
    login(MODERATOR)
    page = client.get("/logs/log1").text
    assert "<img src=x" not in page
    assert page.count("&lt;img src=x") == 2


def test_attachment_url_is_unchanged(client, db, login):
    log = make_log("log1", 1)
    url = "https://cdn.discordapp.com/attachments/1/2/a.png?ex=1&is=2&hm=abc"
    log["messages"][0]["attachments"] = [
        {"id": 1, "filename": "a.png", "is_image": True, "size": 1, "url": url}
    ]
    db.logs.docs = [log]
    login(MODERATOR)
    page = client.get("/logs/log1").text
    assert page.count(url.replace("&", "&amp;") + '"') == 2


def test_open_log_without_closer(client, db, login):
    db.logs.docs = [make_log("log1", 1, open=True, closed_at=None, closer=None)]
    login(MODERATOR)
    assert client.get("/").status_code == 200
    assert client.get("/logs/log1").status_code == 200


def test_home_shows_open_and_closed_logs(client, db, login):
    db.logs.docs = [make_log("log1", 1, open=True, closed_at=None, closer=None)]
    login(MODERATOR)
    assert ">Open<" in client.get("/").text

    db.logs.docs = [make_log("log1", 1)]
    assert ">Closed<" in client.get("/").text
