from fastapi import Request
from fastapi.routing import APIRoute

from app.core.errors import ApiError


class SmallJsonRoute(APIRoute):
    """Bound actual bytes, including chunked bodies, before JSON decoding."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            if request.method in {"POST", "PATCH", "DELETE"}:
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 32768:
                        raise ApiError("PAYLOAD_TOO_LARGE", "请求内容过大。", 413)
                    body.extend(chunk)
                if body:
                    if (
                        request.headers.get("content-type", "").split(";")[0].strip().lower()
                        != "application/json"
                    ):
                        raise ApiError("VALIDATION_ERROR", "请使用 JSON。", 415)
                    try:
                        body.decode("utf-8")
                    except UnicodeDecodeError:
                        raise ApiError("VALIDATION_ERROR", "请使用 UTF-8。", 400) from None

                async def replay():
                    return {"type": "http.request", "body": bytes(body), "more_body": False}

                request = Request(request.scope, replay)
            return await handler(request)

        return bounded
