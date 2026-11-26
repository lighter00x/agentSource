"""API 依赖：注入进程级 Services。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from drugpaper.services import Services


def get_services(request: Request) -> Services:
    sv: Services = request.app.state.services
    return sv


ServicesDep = Annotated[Services, Depends(get_services)]
