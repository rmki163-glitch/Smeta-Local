"""
Настройки запуска программы: порт локального сервера.

Хранятся в app_settings.json рядом с базой, чтобы читаться до запуска
сервера. Порт можно менять только в безопасном диапазоне и только если
он не занят другой программой.
"""

import json
import os
import socket
from pathlib import Path

from app.config import resolve_db_path

CONFIG_NAME = "app_settings.json"
DEFAULT_PORT = 8000
PORT_MIN = 1024
PORT_MAX = 49151


def parse_port(value) -> int:
    text = str(value).strip() if value is not None else ""
    try:
        port = int(text)
    except (TypeError, ValueError):
        raise ValueError("Порт должен быть целым числом") from None
    if not (PORT_MIN <= port <= PORT_MAX):
        raise ValueError(f"Порт должен быть в диапазоне {PORT_MIN}–{PORT_MAX}")
    return port


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


class RuntimeSettings:
    def __init__(self, db_path: Path):
        self.config_path = Path(db_path).parent / CONFIG_NAME

    def load(self) -> dict:
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        port = DEFAULT_PORT
        if isinstance(data, dict):
            try:
                port = parse_port(data.get("port", DEFAULT_PORT))
            except ValueError:
                port = DEFAULT_PORT
        return {"port": port}

    def save_port(self, value, running_port: int = None) -> int:
        env_value = os.environ.get("SMETA_PORT")
        if env_value:
            raise ValueError(
                "Порт задан переменной окружения SMETA_PORT. "
                "Уберите её, чтобы управлять портом из программы."
            )
        port = parse_port(value)
        if port != running_port and not is_port_free(port):
            raise ValueError(f"Порт {port} занят другой программой — выберите другой.")
        cfg = self.load()
        cfg["port"] = port
        tmp = self.config_path.with_name(CONFIG_NAME + ".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)
        return port

    def resolve_port(self, env_value: str = None) -> int:
        if env_value is None:
            env_value = os.environ.get("SMETA_PORT")
        if env_value:
            try:
                return parse_port(env_value)
            except ValueError:
                pass
        return self.load()["port"]

    def info(self, active_port: int = None) -> dict:
        active = active_port or self.resolve_port()
        configured = self.resolve_port()
        return {
            "running_port": active,
            "configured_port": configured,
            "pending": configured != active,
            "url": f"http://127.0.0.1:{active}",
            "next_url": f"http://127.0.0.1:{configured}",
            "min": PORT_MIN,
            "max": PORT_MAX,
            "env_override": bool(os.environ.get("SMETA_PORT")),
            "env_value": os.environ.get("SMETA_PORT", ""),
            "config_path": str(self.config_path),
        }


manager = RuntimeSettings(resolve_db_path())
