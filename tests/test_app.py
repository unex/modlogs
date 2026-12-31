import re

from conftest import Discord, make_log

MODERATOR = Discord({1: (0, ["50"])})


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


def test_headers(client):
    response = client.get("/logs/log1")
    csp = response.headers["content-security-policy"]
    assert "unsafe" not in csp

    page = re.sub(r"<!--.*?-->", "", client.get("/logout").text, flags=re.DOTALL)
    scripts = re.findall(r'<script src="(https:[^"]+)"', page)
    assert len(scripts) == 3
    assert all(url in csp for url in scripts)


# Pages


def test_messages_are_escaped(client, db, login):
    evil = "`<img src=x onerror=alert(1)>`"
    db.logs.docs = [make_log("log1", 1, content=evil, close_message=evil)]
    login(MODERATOR)
    page = client.get("/logs/log1").text
    assert "<img src=x" not in page
    assert page.count("&lt;img src=x") == 2
