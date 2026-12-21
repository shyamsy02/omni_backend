class SecurityHeadersMiddleware:
    """Pure ASGI security headers middleware.
    Avoids BaseHTTPMiddleware to prevent buffering or breaking SSE streams.
    Removes X-Frame-Options (uses CSP frame-ancestors).
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                h = dict(message.get("headers", []))
                def put(k, v):
                    h[k.encode("latin-1")] = v.encode("latin-1")

                put("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
                put("X-Content-Type-Options", "nosniff")
                put("Referrer-Policy", "strict-origin-when-cross-origin")
                if path.startswith("/widget") or path.startswith("/api/v1/public/widget"):
                    # Allow frame-ancestors for widget embedding
                    put("Content-Security-Policy", "frame-ancestors *")
                else:
                    put("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
                message["headers"] = list(h.items())
            await send(message)

        await self.app(scope, receive, send_wrapper)
