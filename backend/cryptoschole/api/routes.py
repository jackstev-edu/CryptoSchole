"""REST API. Milestone-1 skeleton: health only."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()


def rt(request: Request):
    return request.app.state.runtime


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    return rt(request).health()
