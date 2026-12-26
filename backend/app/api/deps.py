"""Shared API dependencies: authentication, CSRF guard, rate limiting."""

import ipaddress
import time
import uuid
from functools import lru_cache

import redis.asyncio as aioredis
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models import User

bearer = HTTPBearer(auto_error=False)
_redis: aioredis.Redis | None = None

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSRF_HEADER = "x-requested-with"


def get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    return _redis


async def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    token = None
    via_cookie = False
    if creds and creds.scheme.lower() == "bearer":
        token = creds.credentials
    elif settings.cookie_name in request.cookies:
        token = request.cookies[settings.cookie_name]
        via_cookie = True
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated",
                                 headers={"WWW-Authenticate": "Bearer"})
    if not token:
        raise unauthorized
    # Cookie auth is CSRF-prone: state-changing requests must carry a custom header, which
    # cross-site forms cannot set (and CORS blocks for scripts from other origins).
    if via_cookie and request.method not in SAFE_METHODS and CSRF_HEADER not in request.headers:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing CSRF header")
    payload = decode_access_token(token)
    if not payload:
        raise unauthorized
    try:
        user = await db.get(User, uuid.UUID(payload["sub"]))
    except (ValueError, KeyError):
        raise unauthorized from None
    if user is None or not user.is_active:
        raise unauthorized
    return user


@lru_cache(maxsize=1)
def _trusted_networks() -> tuple:
    return tuple(ipaddress.ip_network(p, strict=False) for p in settings.trusted_proxies)


def _is_trusted(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _trusted_networks())


def client_ip(request: Request) -> str:
    """The real client address. X-Forwarded-For is honoured only when the direct peer is a trusted
    proxy (TRUSTED_PROXIES); the right-most untrusted hop is the client, so a client cannot spoof it."""
    peer = request.client.host if request.client else "unknown"
    if not _is_trusted(peer):
        return peer
    hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted(hop):
            return hop
    return hops[0] if hops else peer


def rate_limit(bucket: str, per_minute_setting: str):
    """Fixed-window rate limiter in Redis keyed by client IP (fails open if Redis is down)."""

    async def dep(request: Request):
        limit = getattr(settings, per_minute_setting)
        ip = client_ip(request)
        key = f"rl:{bucket}:{ip}:{int(time.time() // 60)}"
        try:
            r = get_redis()
            n = await r.incr(key)
            if n == 1:
                await r.expire(key, 70)
        except Exception:
            return
        if n > limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests, slow down",
                                headers={"Retry-After": "60"})

    return dep
