import re
from datetime import datetime

import pytest
from conftest import PERSON, Discord, make_log

import app as app_module

BOTH = {1: (0, ["50"]), 2: (0, ["50"])}
ALICE = {**PERSON, "id": "100000000000000001", "name": "Alice"}
BOB = {**PERSON, "id": "100000000000000002", "name": "b.b", "discriminator": "1234"}


def keys(response):
    assert response.status_code == 200
    return re.findall(r'/logs/([^"]+)"', response.text)


@pytest.fixture(params=["string", "date"])
def home(request, client, db, login):
    """Three logs, with created_at stored as a string or as a date."""

    def created(*args):
        value = datetime(*args)
        return f"{value}+00:00" if request.param == "string" else value

    db.logs.docs = [
        make_log("a1", 1, recipient=ALICE, created_at=created(2024, 1, 1, 0, 0)),
        make_log("b2", 2, recipient=BOB, created_at=created(2024, 1, 2, 23, 59)),
        make_log("a3", 2, recipient=ALICE, created_at=created(2024, 1, 3, 0, 0)),
    ]
    login(Discord(BOTH))
    return lambda **params: client.get("/", params=params)


@pytest.mark.parametrize(
    "params, expected",
    [
        ({}, ["a3", "b2", "a1"]),
        ({"guild": "", "user": "", "from": "", "to": "", "sort": "newest"}, ["a3", "b2", "a1"]),
        ({"sort": "oldest"}, ["a1", "b2", "a3"]),
        ({"guild": "2"}, ["a3", "b2"]),
        ({"guild": "99"}, []),
        ({"guild": "x"}, []),
        ({"user": "100000000000000001"}, ["a3", "a1"]),
        ({"user": "99999999999999999999"}, []),
        ({"user": " LIC "}, ["a3", "a1"]),
        ({"user": "b.b#1234"}, ["b2"]),
        ({"user": "b.b#9999"}, []),
        ({"user": "..."}, []),
        ({"user": "(["}, []),
        ({"user": "\0b.b"}, ["b2"]),
        ({"from": "2024-01-02"}, ["a3", "b2"]),
        ({"to": "2024-01-02"}, ["b2", "a1"]),
        ({"from": "2024-01-02", "to": "2024-01-02"}, ["b2"]),
        ({"guild": "2", "user": "alice", "from": "2024-01-03"}, ["a3"]),
    ],
)
def test_filters(home, params, expected):
    assert keys(home(**params)) == expected


@pytest.mark.parametrize("value", ["nope", "2024-13-01", "9999-12-31"])
def test_invalid_date(home, value):
    assert home(**{"to": value}).status_code == 400


def test_guild_filter_does_not_give_access(client, login):
    login(Discord({1: (0, ["50"])}))
    page = client.get("/?guild=2")
    assert keys(page) == []
    assert "guild 2" not in page.text


def test_filters_are_escaped(home):
    assert '"><b>' not in home(user='"><b>', guild='"><b>').text


def test_pages(client, db, login, monkeypatch):
    monkeypatch.setattr(app_module, "PAGE_SIZE", 2)
    # The same time for all logs: the order must still be stable
    db.logs.docs = [make_log(f"k{i}", 1) for i in range(5)]
    login(Discord(BOTH))

    pages = [client.get("/", params={"page": n, "user": "bob"}) for n in (1, 2, 3)]
    assert [keys(p) for p in pages] == [["k4", "k3"], ["k2", "k1"], ["k0"]]
    assert "Showing 3–4 of 5" in pages[1].text
    assert 'rel="next" href="/?user=bob&amp;page=3"' in pages[1].text
    assert 'rel="prev"' not in pages[0].text
    assert 'rel="next"' not in pages[2].text

    assert keys(client.get("/?page=999")) == ["k0"]
    assert keys(client.get("/?page=-1")) == ["k4", "k3"]


def test_login_keeps_the_filters(client, login):
    client.get("/?guild=1&user=a%26b")
    assert login(Discord(BOTH)).headers["location"] == "/?guild=1&user=a%26b"


def test_long_query_does_not_break_login(client, login):
    client.get("/?user=" + "a" * 5000)
    assert login(Discord(BOTH)).headers["location"] == "/"


def test_form_is_allowed_by_csp(home):
    assert "form-action 'self'" in home().headers["content-security-policy"]
