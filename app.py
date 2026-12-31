"""Coplar 动态域名服务控制台：可视化配置、启停、节拍与日志。"""
import logging
import os
import socket
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

import service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

svc = service.TunnelService()
if getattr(sys, "frozen", False):
    STATIC_DIR = os.path.join(
        getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "static"
    )
else:
    STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _port_available(host: str, port: int) -> bool:
    bind_host = "0.0.0.0" if host in ("0.0.0.0", "127.0.0.1", "localhost", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind_host, port))
            return True
        except OSError:
            return False


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    svc.stop()


app = FastAPI(title="Coplar 动态域名服务", version="2.0.0", lifespan=lifespan)


@app.get("/api/status")
def status():
    return svc.status()


@app.get("/api/config")
def get_config():
    return service.public_config(svc.get_config())


@app.put("/api/config")
def put_config(payload: dict):
    current = svc.get_config()["server"]
    incoming = payload.get("server") or {}
    new_port = incoming.get("port", current.get("port"))
    try:
        new_port = int(new_port)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="端口必须是数字")
    if new_port != int(current.get("port")) and not _port_available(
        str(incoming.get("host", current.get("host"))), new_port
    ):
        raise HTTPException(status_code=400, detail=f"端口 {new_port} 已被占用，请换一个")
    try:
        cfg = svc.update_config(payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"配置不合法：{exc}") from exc
    return {"ok": True, "config": service.public_config(cfg)}


@app.post("/api/start")
def start():
    try:
        started = svc.start()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "started": started, "running": svc.running()}


@app.post("/api/stop")
def stop():
    stopped = svc.stop()
    return {"ok": True, "stopped": stopped, "running": svc.running()}


@app.post("/api/fetch-now")
def fetch_now():
    try:
        result = svc.fetch_now()
    except Exception as exc:  # noqa: BLE001 - 页面直接展示原因
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **result}


@app.post("/api/test-email")
def test_email():
    try:
        result = svc.test_email()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **result}


@app.get("/api/logs")
def logs(limit: int = 200):
    return {"logs": svc.logs(max(1, min(limit, 300)))}


@app.post("/api/logs/clear")
def clear_logs():
    svc.clear_logs()
    return {"ok": True}


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
