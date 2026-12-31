"""Coplar 动态域名服务：定时读取本地 Coplar 隧道地址，变化时发邮件通知。"""
import copy
import json
import logging
import os
import smtplib
import sys
import threading
from collections import deque
from datetime import datetime
from email.message import EmailMessage
from typing import Optional

import requests

logger = logging.getLogger("coplar-service")

BASE_DIR = os.path.dirname(
    os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__)
)
CONFIG_PATH = os.getenv("CONFIG_PATH", os.path.join(BASE_DIR, "config.json"))

MASK = "********"
INTERVAL_MIN = 30
INTERVAL_MAX = 86400

DEFAULT_CONFIG = {
    "server": {
        "host": "127.0.0.1",
        "port": 9300,
    },
    "coplar": {
        "base_url": "http://localhost:9200",
        "email": "",
        "password": "",
    },
    "smtp": {
        "host": "smtp.qq.com",
        "port": 587,
        "security": "starttls",
        "sender": "",
        "auth_code": "",
        "nickname": "Coplar 域名服务",
    },
    "recipients": [],
    "subject": "轨迹守护 动态域名",
    "interval_seconds": 120,
    "send_on_change_only": True,
}


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def url_signature(urls) -> tuple[str, ...]:
    """Order-independent identity of the tunnel address set."""
    return tuple(sorted({str(url) for url in urls if url}))


def load_sent_state(path: str) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return []
    urls = data.get("urls") if isinstance(data, dict) else data
    if not isinstance(urls, list):
        return []
    return [str(url) for url in urls if isinstance(url, str) and url]


def save_sent_state(path: str, urls: list[str], sent_at: Optional[str]) -> None:
    payload = {"urls": list(urls), "sent_at": sent_at}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _migrate_v1(raw: dict) -> dict:
    """兼容旧版 config.json（account / send_email / receive_email / time_task）。"""
    account = raw.get("account") or {}
    send = raw.get("send_email") or {}
    recv = raw.get("receive_email") or {}
    recv_qq = str(recv.get("recv_qq") or "").strip()
    return {
        "coplar": {
            "base_url": "http://localhost:9200",
            "email": str(account.get("email") or ""),
            "password": str(account.get("password") or ""),
        },
        "smtp": {
            "host": "smtp.qq.com",
            "port": 587,
            "security": "starttls",
            "sender": str(send.get("send_qq") or ""),
            "auth_code": str(send.get("key") or ""),
            "nickname": "Coplar 域名服务",
        },
        "recipients": [recv_qq] if recv_qq else [],
        "subject": "轨迹守护 动态域名",
        "interval_seconds": 120,
        "send_on_change_only": True,
        }


def normalize_config(raw: dict) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if isinstance(raw.get("server"), dict):
        cfg["server"].update(
            {k: v for k, v in raw["server"].items() if v is not None}
        )
    cfg["server"]["host"] = str(cfg["server"].get("host") or "127.0.0.1").strip()
    try:
        port = int(cfg["server"].get("port") or 9300)
    except (TypeError, ValueError):
        port = 9300
    cfg["server"]["port"] = max(1, min(65535, port))

    for section in ("coplar", "smtp"):
        if isinstance(raw.get(section), dict):
            cfg[section].update(
                {k: v for k, v in raw[section].items() if v is not None}
            )

    cfg["smtp"]["port"] = int(cfg["smtp"].get("port") or 587)
    security = str(cfg["smtp"].get("security") or "").lower()
    cfg["smtp"]["security"] = (
        security if security in ("ssl", "starttls", "none") else "starttls"
    )

    recipients = raw.get("recipients")
    if not isinstance(recipients, list):
        recipients = []
    seen = set()
    clean = []
    for item in recipients:
        addr = str(item).strip()
        if addr and addr not in seen:
            seen.add(addr)
            clean.append(addr)
    cfg["recipients"] = clean

    cfg["subject"] = str(raw.get("subject") or cfg["subject"])
    try:
        interval = int(raw.get("interval_seconds") or cfg["interval_seconds"])
    except (TypeError, ValueError):
        interval = DEFAULT_CONFIG["interval_seconds"]
    cfg["interval_seconds"] = max(INTERVAL_MIN, min(INTERVAL_MAX, interval))
    cfg["send_on_change_only"] = bool(
        raw.get("send_on_change_only", cfg["send_on_change_only"])
    )
    return cfg


def load_config(path: str) -> dict:
    if not os.path.exists(path):
        return copy.deepcopy(DEFAULT_CONFIG)
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if "coplar" not in raw:
        raw = _migrate_v1(raw)
    return normalize_config(raw)


def save_config(path: str, cfg: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def public_config(cfg: dict) -> dict:
    pub = copy.deepcopy(cfg)
    pub["coplar"]["has_password"] = bool(cfg["coplar"].get("password"))
    pub["smtp"]["has_auth_code"] = bool(cfg["smtp"].get("auth_code"))
    if pub["coplar"].get("password"):
        pub["coplar"]["password"] = MASK
    if pub["smtp"].get("auth_code"):
        pub["smtp"]["auth_code"] = MASK
    return pub


def merge_secrets(incoming: dict, current: dict) -> dict:
    """界面回传的密码字段为掩码或空时，保留原值。"""
    merged = copy.deepcopy(incoming)
    pairs = (
        ("coplar", "password"),
        ("smtp", "auth_code"),
    )
    for section, key in pairs:
        value = (merged.get(section) or {}).get(key)
        if value in (None, "", MASK):
            merged.setdefault(section, {})[key] = (current.get(section) or {}).get(
                key, ""
            )
    return merged


def deep_merge(base: dict, incoming: dict) -> dict:
    """按字段合并，允许客户端只提交部分配置。"""
    merged = copy.deepcopy(base)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


class TunnelService:
    def __init__(self, config_path: str = CONFIG_PATH, state_path: str = ""):
        self.config_path = config_path
        self.state_path = state_path or os.getenv("STATE_PATH") or os.path.join(
            os.path.dirname(os.path.abspath(config_path)), "sent_state.json"
        )
        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._logs = deque(maxlen=300)
        self._domains: list[dict] = []
        self._fetched_at: Optional[str] = None
        self._sent_at: Optional[str] = None
        self._sent_to: list[str] = []
        self._sent_urls: list[str] = load_sent_state(self.state_path)
        self._last_error: Optional[str] = None
        self._checks = 0

        self.config = load_config(config_path)
        save_config(config_path, self.config)
        self._log("info", "服务已就绪，配置已加载")
        if self._sent_urls:
            self._log("info", f"已恢复上次发送记录（{len(self._sent_urls)} 个地址）")

    # ---------- 日志 ----------
    def _log(self, level: str, message: str) -> None:
        entry = {"ts": _now_text(), "level": level, "message": message}
        self._logs.append(entry)
        logger.log(
            {"info": logging.INFO, "warn": logging.WARNING}.get(level, logging.ERROR),
            message,
        )

    def logs(self, limit: int = 200) -> list[dict]:
        with self._lock:
            items = list(self._logs)
        return items[-limit:]

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    # ---------- 配置 ----------
    def get_config(self) -> dict:
        with self._lock:
            return copy.deepcopy(self.config)

    def update_config(self, incoming: dict) -> dict:
        with self._lock:
            merged = deep_merge(self.config, incoming)
            merged = merge_secrets(merged, self.config)
            cfg = normalize_config(merged)
            self.config = cfg
            save_config(self.config_path, cfg)
        self._log("info", "配置已保存")
        self._wake_event.set()
        return cfg

    # ---------- 启停与状态 ----------
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> bool:
        with self._lock:
            if self.running():
                return False
            cfg = self.config
            if not cfg["recipients"]:
                raise ValueError("请先配置至少一个收件邮箱")
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop, name="coplar-worker", daemon=True
            )
            self._thread.start()
        self._log(
            "info", f"服务已启动，节拍 {self.config['interval_seconds']} 秒"
        )
        return True

    def stop(self) -> bool:
        with self._lock:
            thread = self._thread
            if not thread or not thread.is_alive():
                self._thread = None
                return False
            self._stop_event.set()
            self._wake_event.set()
        thread.join(timeout=8)
        with self._lock:
            self._thread = None
        self._log("info", "服务已停止")
        return True

    def status(self) -> dict:
        with self._lock:
            return {
                "running": self.running(),
                "config": public_config(self.config),
                "domains": copy.deepcopy(self._domains),
                "fetched_at": self._fetched_at,
                "sent_at": self._sent_at,
                "sent_to": list(self._sent_to),
                "last_error": self._last_error,
                "checks": self._checks,
                "server_time": _now_text(),
            }

    # ---------- 核心流程 ----------
    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 - 保留线程存活
                self._fail(exc)
            interval = int(self.get_config().get("interval_seconds") or 120)
            self._wake_event.wait(timeout=interval)
            self._wake_event.clear()

    def run_once(self, force_send: bool = False) -> dict:
        with self._run_lock:
            cfg = self.get_config()
            domains = fetch_tunnels(cfg)
            with self._lock:
                self._checks += 1
                self._fetched_at = _now_text()
                prev_urls = [d["url"] for d in self._domains]
                now_urls = [d["url"] for d in domains]
                self._domains = domains
                self._last_error = None

            if not domains:
                raise RuntimeError("Coplar 未返回任何公网地址，请检查隧道是否在线")

            now_sig = url_signature(now_urls)
            # 比较签名而不是列表：cpolar 每次返回的隧道顺序并不固定。
            changed = now_sig != url_signature(prev_urls)
            # 以“上次成功发送的地址”为准：发送失败时下一轮会重试。
            should_send = (
                force_send
                or not cfg["send_on_change_only"]
                or now_sig != url_signature(self._sent_urls)
            )
            if not should_send:
                self._log(
                    "info", f"地址未变化，跳过发送（{len(domains)} 个隧道）"
                )
                return {"sent": False, "changed": False, "domains": domains}

            recipients = cfg["recipients"]
            if not recipients:
                raise ValueError("未配置收件邮箱")
            send_tunnel_mail(cfg, domains, self._fetched_at)
            sent_at = _now_text()
            with self._lock:
                self._sent_at = sent_at
                self._sent_to = list(recipients)
                self._sent_urls = list(now_sig)
                sent_urls = list(self._sent_urls)
            self._persist_sent_state(sent_urls, sent_at)
            self._log(
                "info",
                f"已发送动态域名邮件给 {len(recipients)} 个邮箱（{len(domains)} 个隧道）",
            )
            return {"sent": True, "changed": changed, "domains": domains}

    def fetch_now(self) -> dict:
        try:
            return self.run_once(force_send=False)
        except Exception as exc:
            self._fail(exc)
            raise

    def test_email(self) -> dict:
        cfg = self.get_config()
        if not cfg["recipients"]:
            raise ValueError("请先配置收件邮箱")
        domains = self._domains or fetch_tunnels(cfg)
        send_tunnel_mail(cfg, domains, _now_text(), test=True)
        self._log("info", f"测试邮件已发送给 {len(cfg['recipients'])} 个邮箱")
        return {"recipients": cfg["recipients"]}

    def _persist_sent_state(self, urls: list[str], sent_at: Optional[str]) -> None:
        try:
            save_sent_state(self.state_path, urls, sent_at)
        except OSError as exc:
            self._log("warn", f"发送记录未能保存到 {self.state_path}：{exc}")

    def _fail(self, exc: Exception) -> None:
        with self._lock:
            self._last_error = str(exc)
        self._log("error", f"本轮执行失败：{exc}")


# ---------- Coplar 接口 ----------
def _headers_common() -> dict:
    return {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
        ),
    }


def acquire_token(cfg: dict) -> str:
    base = cfg["coplar"]["base_url"].rstrip("/")
    resp = requests.post(
        f"{base}/api/v1/user/login",
        json={
            "email": cfg["coplar"]["email"],
            "password": cfg["coplar"]["password"],
        },
        headers={**_headers_common(), "Content-Type": "application/json;charset=UTF-8"},
        timeout=10,
    )
    resp.raise_for_status()
    payload = resp.json()
    token = (payload.get("data") or {}).get("token")
    if not token:
        raise RuntimeError("Coplar 登录失败，未返回 token")
    return token


def fetch_tunnels(cfg: dict) -> list[dict]:
    token = acquire_token(cfg)
    base = cfg["coplar"]["base_url"].rstrip("/")
    resp = requests.get(
        f"{base}/api/v1/tunnels",
        headers={**_headers_common(), "Authorization": f"Bearer {token}"},
        timeout=10,
    )
    resp.raise_for_status()
    payload = resp.json().get("data", resp.json())

    domains: list[dict] = []
    seen: set[str] = set()

    def walk(node, context: Optional[str] = None) -> None:
        if isinstance(node, dict):
            name = node.get("name") if isinstance(node.get("name"), str) else context
            url = node.get("public_url")
            if isinstance(url, str) and url.startswith("http"):
                norm = {**node}
                norm["url"] = url.rstrip("/")
                norm["name"] = name or ""
                local = (
                    node.get("local_addr")
                    or node.get("local_address")
                    or node.get("local_url")
                    or ""
                )
                norm["local"] = str(local)
                if norm["url"] not in seen:
                    seen.add(norm["url"])
                    domains.append(
                        {"url": norm["url"], "name": norm["name"], "local": norm["local"]}
                    )
            for value in node.values():
                walk(value, name)
        elif isinstance(node, list):
            for item in node:
                walk(item, context)

    walk(payload)
    return domains


# ---------- 邮件 ----------
def build_message(cfg: dict, domains: list[dict], when: str, test: bool = False) -> EmailMessage:
    smtp = cfg["smtp"]
    recipients = cfg["recipients"]
    lines = [
        "轨迹守护 - 动态域名",
        "",
        "客户端会自动尝试下列地址的 /health，可用的那个就是后端地址：",
    ]
    for item in domains:
        lines.append(f"TUNNEL: {item['url']}")
        if item.get("name"):
            lines.append(f"  名称: {item['name']}")
        if item.get("local"):
            lines.append(f"  本地: {item['local']}")
    if not domains:
        lines.append("TUNNEL: （暂未获取到地址）")
    lines += [
        "",
        f"更新时间: {when}",
        f"检查节拍: {cfg['interval_seconds']} 秒",
    ]
    if test:
        lines += ["", "这是一封测试邮件，用于确认收发链路正常。"]

    msg = EmailMessage()
    msg["From"] = (
        f"{smtp['nickname']} <{smtp['sender']}>"
        if smtp.get("nickname")
        else smtp["sender"]
    )
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = cfg["subject"] + ("（测试）" if test else "")
    msg.set_content("\n".join(lines), charset="utf-8")
    return msg


def send_tunnel_mail(cfg: dict, domains: list[dict], when: str, test: bool = False) -> None:
    smtp = cfg["smtp"]
    if not smtp.get("sender"):
        raise ValueError("SMTP 发件邮箱未配置")
    msg = build_message(cfg, domains, when, test=test)
    host = smtp["host"]
    port = int(smtp["port"])
    security = smtp["security"]

    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        client = smtplib.SMTP(host, port, timeout=20)
    try:
        if security == "starttls":
            client.starttls()
        if smtp.get("auth_code"):
            client.login(smtp["sender"], smtp["auth_code"])
        client.send_message(msg)
    finally:
        try:
            client.quit()
        except Exception:
            pass
