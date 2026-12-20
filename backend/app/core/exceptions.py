"""统一异常与错误码。"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def _sanitize_detail(errors: list[dict]) -> list[dict]:
    """仅保留 JSON 可序列化字段（bytes 输入体会让 json.dumps 炸成 500）。"""
    return [{k: v for k, v in err.items() if k in ("loc", "msg", "type")} for err in errors]


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        import logging

        logging.getLogger("app.request").warning(
            "422 %s %s detail=%s", request.method, request.url.path, _sanitize_detail(exc.errors()[:3])
        )
        return JSONResponse(
            status_code=422,
            content={
                "code": "VALIDATION_ERROR",
                "message": "参数校验失败",
                "detail": _sanitize_detail(exc.errors()[:20]),
            },
        )

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": "HTTP_ERROR", "message": str(exc.detail)},
        )

    @app.exception_handler(Exception)
    async def _internal(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"code": "INTERNAL_ERROR", "message": "服务器内部错误", "detail": str(exc)},
        )
