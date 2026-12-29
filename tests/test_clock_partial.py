"""Контракт областей часов и частоты обновления при экспериментальном драйвере."""

from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageChops

from server.app import TRMNLService
from server.renderer import render_frame
from server.storage import Storage


class ClockPartialTests(unittest.TestCase):
    @patch("server.renderer.pick_speech_bubble", return_value="Проверка часов")
    def test_only_clock_regions_change_across_minutes_and_hour(self, _bubble):
        # Реплика кота меняется по часам: это отдельный контент, запускающий таймер очистки.
        for mode in ("todo", "weather", "dashboard", "agent"):
            state = {"active_mode": mode, "todos": [], "device": {"online": False}}
            previous = None
            for hour, minute in ((12, 58), (12, 59), (13, 0), (13, 1)):
                frame = render_frame(state, {}, now=datetime(2026, 12, 28, hour, minute).timestamp())
                current = Image.open(BytesIO(frame.png_bytes)).convert("RGB")
                if previous is not None:
                    with self.subTest(mode=mode, hour=hour, minute=minute):
                        diff = ImageChops.difference(previous, current)
                        self.assertIsNotNone(diff.getbbox())
                        diff.paste(0, (760, 12, 864, 52))
                        if mode == "dashboard":
                            diff.paste(0, (24, 72, 328, 172))
                        self.assertIsNone(diff.getbbox(), "Изменение вышло за область часов прошивки")
                previous = current

    def test_each_minute_only_with_enabled_online_device(self):
        with TemporaryDirectory() as tmp, patch("server.app.WeatherService.get_weather", return_value={}):
            service = TRMNLService(storage=Storage(Path(tmp) / "state.json"))
            base = datetime(2026, 12, 28, 12, 1).timestamp()
            for online, enabled, expected in ((True, True, 2), (False, True, 1), (True, False, 1)):
                with self.subTest(online=online, enabled=enabled), patch.object(
                    service.storage, "get_device_status", return_value={"online": online, "partial_updates_enabled": enabled}
                ), patch.object(service, "rebuild_frame") as rebuild:
                    service._last_minute_key = ""
                    for timestamp in (base, base + 60):
                        service._bg_stop = Mock()
                        service._bg_stop.wait.side_effect = [False, True]
                        with patch("server.app.time.time", return_value=timestamp):
                            service._background_tick()
                    self.assertEqual(rebuild.call_count, expected)

    def test_old_firmware_heartbeat_disables_minute_updates(self):
        with TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp) / "state.json")
            self.assertTrue(storage.update_device({"partial_updates_enabled": True})["partial_updates_enabled"])
            self.assertFalse(storage.update_device({})["partial_updates_enabled"])
            self.assertFalse(storage.update_device({"partial_updates_enabled": "false"})["partial_updates_enabled"])


if __name__ == "__main__":
    unittest.main()
