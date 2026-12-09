"""Uniform response body: {"code": 0, "message": "ok", "data": ...}.

code is 0 for success and the HTTP status code for failures, so a client can
branch on one integer without parsing prose.  A 304 response has no body.
"""

from __future__ import annotations

from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse


def envelope(data: Any = None, *, code: int = 0, message: str = "ok") -> dict[str, Any]:
    return {"code": code, "message": message, "data": data}


def ok(data: Any = None, *, status_code: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(envelope(data)),
        headers=headers,
    )


def fail(
    status_code: int,
    message: str,
    *,
    data: Any = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(envelope(data, code=status_code, message=message)),
        headers=headers,
    )
