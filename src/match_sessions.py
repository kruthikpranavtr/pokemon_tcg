"""
One match per browser. The server used to hold a single match, so two visitors played each other's cards.

`MatchSessions` behaves like the match engine of the current visitor. The visitor is known by the
`match_id` cookie; clients without it (scripts, tests) share the "default" match.
"""
import re
import secrets
from collections import OrderedDict
from contextvars import ContextVar
from http.cookies import CookieError, SimpleCookie
from threading import Lock

_current: ContextVar[str] = ContextVar("match_id", default="default")
COOKIE = "match_id"


class MatchSessions:
    def __init__(self, create, limit: int = 200):
        self.__dict__.update(_create=create, _limit=limit, _matches=OrderedDict(), _lock=Lock())

    def current(self):
        key = _current.get()
        with self._lock:
            if key not in self._matches:
                self._matches[key] = self._create()
                for old in [k for k in self._matches if k != "default"][:max(0, len(self._matches) - self._limit)]:
                    del self._matches[old]
            self._matches.move_to_end(key)
            return self._matches[key]

    def __getattr__(self, name):
        return getattr(self.current(), name)

    def __setattr__(self, name, value):
        setattr(self.current(), name, value)


class MatchCookie:
    """ASGI middleware: reads the cookie, and gives a new one to a browser that opens the page."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        try:
            found = SimpleCookie(headers.get(b"cookie", b"").decode("latin-1")).get(COOKIE)
        except CookieError:
            found = None
        match_id = found.value if found and re.fullmatch(r"[\w-]{20,64}", found.value) else None
        new = None
        if not match_id and scope["path"] == "/":
            match_id = new = secrets.token_urlsafe(24)
        token = _current.set(match_id or "default")

        async def reply(message):
            if new and message["type"] == "http.response.start":
                secure = "; Secure" if scope.get("scheme") == "https" or headers.get(b"x-forwarded-proto") == b"https" else ""
                message["headers"] = [*message["headers"], (b"set-cookie", f"{COOKIE}={new}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400{secure}".encode())]
            await send(message)

        try:
            await self.app(scope, receive, reply)
        finally:
            _current.reset(token)
