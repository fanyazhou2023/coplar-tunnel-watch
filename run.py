"""Coplar 动态域名服务启动入口：监听地址优先取环境变量，其次 config.json。"""
import os


def main() -> None:
    host = os.getenv("HOST")
    port = os.getenv("PORT")
    if not host or not port:
        import service

        cfg = service.load_config(service.CONFIG_PATH)
        server = cfg.get("server") or {}
        host = host or str(server.get("host") or "127.0.0.1")
        port = port or str(server.get("port") or 9300)

    import uvicorn

    from app import app

    uvicorn.run(app, host=host, port=int(port))


if __name__ == "__main__":
    main()
