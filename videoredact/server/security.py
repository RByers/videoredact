"""Pure-ASGI security layer (CONTRACTS 9 "Security"): Host / Origin checks, per-launch token cookie, response
headers. Pure ASGI (not BaseHTTPMiddleware) so streaming responses (video, SSE) are never buffered."""
from __future__ import annotations

import json
import secrets
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

from .core import Ctx

CSP = ("default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; "
       "frame-ancestors 'none'")
COOKIE = "vr"
LOOPBACK = ("127.0.0.1", "localhost")


def _split_host(h: str) -> tuple[str, str]:
    host, _, port = h.rpartition(":") if ":" in h else (h, "", "")
    return host, port


class SecurityMiddleware:
    def __init__(self, app, ctx: Ctx):
        self.app, self.ctx = app, ctx

    # -- helpers
    def host_ok(self, host: str) -> bool:
        h, p = _split_host(host.lower())
        if h not in LOOPBACK:
            return False
        return self.ctx.port is None or p == str(self.ctx.port)

    def origin_ok(self, origin: str, host: str) -> bool:
        try:
            u = urlsplit(origin)
        except ValueError:
            return False
        # the Origin must be the page we serve: same scheme http, same host:port as the (already validated) Host
        return u.scheme == "http" and u.netloc.lower() == host.lower() and not (u.path or u.query or u.fragment)

    def token_ok(self, headers: dict[str, str]) -> bool:
        if self.ctx.dev:
            return True
        cand = headers.get("x-vr-token")
        if not cand:
            c = SimpleCookie()
            try:
                c.load(headers.get("cookie", ""))
            except Exception:  # noqa: BLE001 - malformed cookie header = no cookie
                pass
            cand = c[COOKIE].value if COOKIE in c else None
        return bool(cand) and secrets.compare_digest(cand.encode(), self.ctx.token.encode())

    # -- ASGI
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host, origin, method = headers.get("host", ""), headers.get("origin"), scope["method"]
        path = scope["path"]

        async def reject(status: int, code: str, detail: str, extra: list | None = None):
            body = json.dumps({"error": code, "detail": detail}).encode()
            await self._send_with_headers(send)({"type": "http.response.start", "status": status, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                *(extra or [])]})
            await send({"type": "http.response.body", "body": body})

        if not self.host_ok(host):
            return await reject(403, "bad_host", "Host must be 127.0.0.1 or localhost on the server port")
        if origin is not None and not self.origin_ok(origin, host):
            return await reject(403, "bad_origin", "cross-origin request refused")
        qs = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if path == "/" and "t" in qs and method == "GET":
            if self.ctx.dev or secrets.compare_digest(qs["t"][0].encode(), self.ctx.token.encode()):
                cookie = f"{COOKIE}={self.ctx.token}; HttpOnly; SameSite=Strict; Path=/"
                return await self._redirect(send, cookie)
            return await reject(403, "bad_token", "invalid launch token")
        if not self.token_ok(headers):
            return await reject(403, "no_token", "open the tokenised URL printed by `serve` first")
        await self.app(scope, receive, self._send_with_headers(send))

    async def _redirect(self, send, cookie: str):
        await self._send_with_headers(send)({"type": "http.response.start", "status": 303, "headers": [
            (b"location", b"/"), (b"set-cookie", cookie.encode()), (b"content-length", b"0")]})
        await send({"type": "http.response.body", "body": b""})

    @staticmethod
    def _send_with_headers(send):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                hs = [(k, v) for k, v in message.get("headers", []) if k.lower() not in (b"cache-control",)]
                hs += [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                       (b"referrer-policy", b"no-referrer")]
                ct = next((v for k, v in hs if k.lower() == b"content-type"), b"")
                if ct.startswith(b"text/html"):
                    hs.append((b"content-security-policy", CSP.encode()))
                message = {**message, "headers": hs}
            await send(message)
        return wrapped
