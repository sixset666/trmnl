"""Настройки платы: проверка типов, сохранение подтверждённых значений и частоты Focus."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from flask import Flask
import requests

from server.app import TRMNLService
from server.display_settings import register_display_settings
from server.storage import Storage


class DisplaySettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Storage(Path(self.tmp.name) / "state.json")
        self.storage.update_device({"ip": "192.168.100.76", "push_port": 8080})
        self.service = Mock(storage=self.storage, device_token="test-device-token")
        app = Flask(__name__)
        register_display_settings(app, self.service)
        self.client = app.test_client()
        self.settings = {"enabled": True, "full_interval_sec": 300, "focus_interval_sec": 5}
        self.network = patch("server.display_settings.requests.Session")
        self.session = self.network.start().return_value.__enter__.return_value
        self.addCleanup(self.network.stop)
        self.session.get.return_value.json.return_value = self.settings

    def test_reads_current_device_settings_and_uses_device_credentials(self):
        response = self.client.get("/api/display/settings")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["settings"], self.settings)
        self.session.get.assert_called_once_with("http://192.168.100.76:8080/partial_cfg", headers={"Authorization": "Bearer test-device-token"}, timeout=(3, 35))

    def test_saves_only_after_firmware_support_check_and_confirmation(self):
        payload = {"enabled": False, "full_interval_sec": 600, "focus_interval_sec": 15}
        self.session.post.return_value.json.return_value = payload
        response = self.client.post("/api/display/settings", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.session.post.call_args.kwargs["json"], payload)
        self.session.post.return_value.json.return_value = self.settings
        self.assertEqual(self.client.post("/api/display/settings", json=payload).status_code, 502)

    def test_invalid_values_never_reach_device(self):
        for field, value in (("enabled", "false"), ("full_interval_sec", True), ("full_interval_sec", 0), ("full_interval_sec", 61), ("full_interval_sec", 3660), ("focus_interval_sec", 1), ("focus_interval_sec", "5")):
            with self.subTest(field=field, value=value):
                response = self.client.post("/api/display/settings", json={**self.settings, field: value})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post("/api/display/settings", json={**self.settings, "ip": "127.0.0.1"}).status_code, 400)
        self.session.get.assert_not_called()
        self.session.post.assert_not_called()

    def test_old_or_unreachable_device_does_not_report_saved(self):
        self.session.get.return_value.json.return_value = {"enabled": True, "full_interval_sec": 300}
        self.assertEqual(self.client.post("/api/display/settings", json=self.settings).status_code, 409)
        self.session.post.assert_not_called()
        self.session.get.side_effect = requests.Timeout()
        self.assertEqual(self.client.get("/api/display/settings").status_code, 502)

    def test_focus_uses_interval_reported_by_device(self):
        self.storage.set_mode("focus")
        with patch("server.app.WeatherService.get_weather", return_value={}):
            service = TRMNLService(storage=self.storage)
        self.storage.update_device({"partial_updates_enabled": True, "focus_refresh_interval_sec": 15})
        with patch.object(self.storage, "get_focus") as focus, patch.object(service, "rebuild_frame") as render:
            for remaining, count in ((1499, 1), (1494, 1), (1485, 1), (1484, 2)):
                focus.return_value = {"active": True, "remaining_sec": remaining}
                service._bg_stop = Mock()
                service._bg_stop.wait.side_effect = [False, True]
                service._background_tick()
                self.assertEqual(render.call_count, count)

    def test_missing_or_invalid_interval_falls_back_for_old_firmware(self):
        for value in (True, "5", 1, 3600, None):
            status = self.storage.update_device({"focus_refresh_interval_sec": value})
            self.assertEqual(status["focus_refresh_interval_sec"], 5)


if __name__ == "__main__":
    unittest.main()
