import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401 — задаёт DATABASE_URL до импорта приложения

from app.services.runtime_settings import (
    DEFAULT_PORT, PORT_MAX, PORT_MIN, RuntimeSettings, is_port_free, parse_port,
)


def _free_port(start=22000):
    for port in range(start, start + 100):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise RuntimeError("нет свободного порта для теста")


class RuntimeSettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="smeta-port-"))
        self.settings = RuntimeSettings(self.dir / "smeta.db")

    def test_default_port(self):
        self.assertEqual(DEFAULT_PORT, self.settings.resolve_port(env_value=""))

    def test_save_and_resolve_port(self):
        port = _free_port()
        with mock.patch.dict(os.environ, {"SMETA_PORT": ""}):
            saved = self.settings.save_port(port, running_port=DEFAULT_PORT)
        self.assertEqual(port, saved)
        self.assertEqual(port, self.settings.resolve_port(env_value=""))
        self.assertTrue((self.dir / "app_settings.json").exists())

    def test_invalid_port_values(self):
        for value in ("", "abc", str(PORT_MIN - 1), str(PORT_MAX + 1)):
            with self.assertRaises(ValueError):
                parse_port(value)

    def test_env_override_wins(self):
        self.assertEqual(9001, self.settings.resolve_port(env_value="9001"))
        self.assertEqual(DEFAULT_PORT, self.settings.resolve_port(env_value="70000"))

    def test_env_override_blocks_saving(self):
        with mock.patch.dict(os.environ, {"SMETA_PORT": "9001"}):
            with self.assertRaises(ValueError):
                self.settings.save_port("8100", running_port=DEFAULT_PORT)

    def test_occupied_port_is_rejected(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", _free_port(23000)))
            busy.listen(1)
            port = busy.getsockname()[1]
            self.assertFalse(is_port_free(port))
            with mock.patch.dict(os.environ, {"SMETA_PORT": ""}):
                with self.assertRaises(ValueError):
                    self.settings.save_port(port, running_port=DEFAULT_PORT)

    def test_info_reports_pending_restart(self):
        port = _free_port(24000)
        with mock.patch.dict(os.environ, {"SMETA_PORT": ""}):
            self.settings.save_port(port, running_port=DEFAULT_PORT)
            info = self.settings.info(active_port=DEFAULT_PORT)
        self.assertTrue(info["pending"])
        self.assertEqual(DEFAULT_PORT, info["running_port"])
        self.assertEqual(port, info["configured_port"])


if __name__ == "__main__":
    unittest.main()
