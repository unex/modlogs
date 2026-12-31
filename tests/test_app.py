from conftest import Discord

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
