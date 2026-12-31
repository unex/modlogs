import os
import traceback
from datetime import datetime, timedelta, timezone
from secrets import compare_digest, token_urlsafe
from urllib.parse import urljoin
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Depends, HTTPException, status
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse

from starlette.middleware.sessions import SessionMiddleware
from itsdangerous.url_safe import URLSafeSerializer

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.collection import Collection
from pymongo import ReturnDocument
from bson.objectid import ObjectId

from aioauth_client import DiscordClient

from models import LogEntry, Config, Guild, CacheGuild, GuildMember, DiscordUser, User

CONNECTION_URI = os.environ.get("CONNECTION_URI")

DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID")
DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET")

LOG_URL = os.environ.get("LOG_URL", "")
SECRET_KEY = os.environ["SECRET_KEY"]
SERIALIZER = URLSafeSerializer(SECRET_KEY)

# How long guild access is trusted before it is checked with discord again
ACCESS_TTL = timedelta(hours=24)

# Discord permission bits
ADMINISTRATOR = 1 << 3
MANAGE_GUILD = 1 << 5

# Discord error codes: unknown guild, unknown member
DISCORD_NOT_FOUND = (10004, 10007)

# The script URLs must match templates/base.html
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src https://code.jquery.com/jquery-3.3.1.slim.min.js"
        " https://cdnjs.cloudflare.com/ajax/libs/popper.js/1.14.3/umd/popper.min.js"
        " https://cdn.jsdelivr.net/npm/bootstrap@4.5.2/dist/js/bootstrap.min.js",
        "style-src 'self' https://fonts.googleapis.com",
        "font-src https://fonts.gstatic.com",
        "img-src 'self' data: https://cdn.discordapp.com https://media.discordapp.net",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ]
)

mongo = AsyncIOMotorClient(CONNECTION_URI)
db = mongo.modmail_bot
logs: Collection = db.logs
users: Collection = db.users
config: Collection = db.config
cache: Collection = db.plugins.Cache


@asynccontextmanager
async def lifespan(app: FastAPI):
    await mongo.admin.command("ismaster")

    yield

    mongo.close()


# The API docs pages need inline scripts, which the CSP blocks
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    https_only=LOG_URL.startswith("https://"),
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def make_discord_session(access_token=None) -> DiscordClient:
    return DiscordClient(
        DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, access_token=access_token
    )


class RequiresAuth(HTTPException):
    pass


async def auth(request: Request):
    request.session.pop("goto", None)

    if "user" in request.session:
        user = await users.find_one(
            {"_id": ObjectId(SERIALIZER.loads(request.session["user"]))}
        )
        if user and access_is_fresh(user):
            return User.model_validate(user)

    raise RequiresAuth(status_code=status.HTTP_401_UNAUTHORIZED)


def access_is_fresh(user: dict) -> bool:
    checked_at = user.get("access_checked_at")
    if not checked_at:
        return False

    # Mongo returns naive datetimes in UTC
    return datetime.now(timezone.utc) - checked_at.replace(tzinfo=timezone.utc) < ACCESS_TTL


@app.exception_handler(RequiresAuth)
async def no_user_exception_handler(request: Request, exc: Exception):
    request.session["goto"] = SERIALIZER.dumps(request.scope["path"])
    return RedirectResponse(request.url_for("login"))


async def get_cached_guilds(guild_ids) -> dict:
    return {
        doc["id"]: CacheGuild(**doc)
        async for doc in cache.find({"id": {"$in": list(guild_ids)}})
    }


@app.get("/")
async def root(request: Request, user=Depends(auth)):
    cached = await get_cached_guilds(user.guilds)
    doc = (
        await logs.find(
            {"guild_id": {"$in": list(map(str, user.guilds))}}, {"messages": 0}
        )
        .sort([("created_at", -1)])
        .to_list(100)
    )
    entries = [LogEntry(**{**x, "guild": cached.get(int(x["guild_id"]))}) for x in doc]
    return templates.TemplateResponse(
        request, "home.html", {"user": user, "entries": entries}
    )


async def discord_get(discord: DiscordClient, path: str, expected: type):
    """Fetch from Discord. Returns None if the guild or membership is gone."""
    try:
        data = await discord.request("GET", path)
    except Exception:
        traceback.print_exc()
        data = None

    if isinstance(data, dict) and data.get("code") in DISCORD_NOT_FOUND:
        return None

    # Errors and rate limits are objects with a "message"
    if not isinstance(data, expected) or (isinstance(data, dict) and "message" in data):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not check your access with discord, try again later",
        )

    return data


async def get_authorized_guilds(discord: DiscordClient):
    user_data = await discord_get(discord, "users/@me", dict)
    guild_data = await discord_get(discord, "users/@me/guilds", list)

    if user_data is None or guild_data is None:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY)

    user = DiscordUser.model_validate(user_data)
    guilds = [Guild.model_validate(obj) for obj in guild_data]
    cached = await get_cached_guilds(g.id for g in guilds)

    # Role and user IDs are unique across discord, so they can be pooled
    user_ids = {user.id}
    for g_id in cached:
        if member := await discord_get(discord, f"users/@me/guilds/{g_id}/member", dict):
            user_ids.update(GuildMember.model_validate(member).roles)

    configs = [Config(**doc) async for doc in config.find()]
    known_bots = {c.bot_id for c in configs}
    # Set by the owner of the bot: valid in every guild the bot shares with the user
    allowed_bots = {c.bot_id for c in configs if user_ids & c.allowed_ids}

    allowed_guilds = []
    for g in guilds:
        if g.id not in cached:
            continue

        bots = known_bots & set(cached[g.id].bot_ids)
        # Discord permissions are only valid in the guild they come from
        if bots & allowed_bots or (bots and g.permissions & (ADMINISTRATOR | MANAGE_GUILD)):
            allowed_guilds.append(g.id)

    # Save an empty list too, that revokes the access of existing sessions
    doc = await users.find_one_and_update(
        {"id": user.id},
        {
            "$set": {
                **user.model_dump(),
                "guilds": allowed_guilds,
                "access_checked_at": datetime.now(timezone.utc),
            }
        },
        upsert=bool(allowed_guilds),
        return_document=ReturnDocument.AFTER,
    )

    return doc if allowed_guilds else None


def login_failed(request: Request, message: str, status_code: int):
    return templates.TemplateResponse(
        request,
        "page.html",
        {"content": message, "retry": True},
        status_code=status_code,
    )


@app.get("/login")
async def login(
    request: Request, code: str = None, state: str = None, error: str = None
):
    if error:
        return login_failed(
            request, "Discord login was cancelled or failed.", status.HTTP_401_UNAUTHORIZED
        )

    if not code:
        state = token_urlsafe()
        auth_url = make_discord_session().get_authorize_url(
            scope="identify guilds guilds.members.read",
            redirect_uri=urljoin(LOG_URL, request.scope["path"]),
            state=state,
            # Skip the consent screen for users who already approved the app
            prompt="none",
        )
        request.session["oauth2_state"] = state
        return RedirectResponse(auth_url)

    # Verify state, it can only be used once
    expected = request.session.pop("oauth2_state", None)
    if not expected or not state or not compare_digest(expected.encode(), state.encode()):
        return login_failed(
            request, "This login link has expired.", status.HTTP_400_BAD_REQUEST
        )

    # Fetch token
    discord = make_discord_session()

    try:
        await discord.get_access_token(
            code, redirect_uri=urljoin(LOG_URL, request.scope["path"])
        )

    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"There was an error authenticating with discord: {e}",
        )

    doc = await get_authorized_guilds(discord)

    if not doc:
        request.session.pop("user", None)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="You do not have access to modlogs in any guilds",
        )

    request.session["user"] = SERIALIZER.dumps(str(doc.get("_id")))

    if goto := request.session.pop("goto", None):
        target = SERIALIZER.loads(goto)
    else:
        target = app.url_path_for("root")

    return RedirectResponse(target)


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return templates.TemplateResponse(
        request, "page.html", {"content": "goodbye"}
    )


@app.get("/logs/{key}")
async def log_page(request: Request, key: str, user=Depends(auth)):
    # Same response for missing and forbidden logs, to not reveal which keys exist
    doc = await logs.find_one(
        {"key": key, "guild_id": {"$in": list(map(str, user.guilds))}}
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Log not found")

    guild_id = int(doc["guild_id"])
    cached = await get_cached_guilds([guild_id])
    entry = LogEntry(**{**doc, "guild": cached.get(guild_id)})

    return templates.TemplateResponse(
        request, "log.html", {"user": user, "entry": entry}
    )
