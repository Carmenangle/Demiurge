"""Local-only controls for the PC pairing listener."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.services.lan_pairing import PairingError, paired
from app.services.request_guard import is_loopback_client

router = APIRouter()


class Device(BaseModel):
    id: str


class InviteOptions(BaseModel):
    host: str = ""


def manager(request: Request):
    if paired(request.scope) or not request.client or not is_loopback_client(request.client.host):
        raise HTTPException(403, "请在电脑本机确认配对")
    return request.app.state.lan_pairing


@router.post("/invite")
async def invite(request: Request, options: InviteOptions | None = None):
    try:
        return await manager(request).begin(options.host if options else "")
    except PairingError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/status")
def status(request: Request):
    return manager(request).status()


@router.post("/approve")
def approve(body: Device, request: Request):
    try:
        manager(request).approve(body.id)
    except PairingError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@router.post("/revoke")
def revoke(body: Device, request: Request):
    manager(request).revoke(body.id)
    return {"ok": True}


@router.post("/stop")
def stop(request: Request):
    manager(request).stop(remember=True)
    return {"ok": True}
