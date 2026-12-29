"""Контракт кадра и защита от лишних циклов обновления физической панели."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageChops

from server.app import TRMNLService
from server.config import FRAME_BYTES, MODES, PLANE_BYTES, SCREEN_HEIGHT, SCREEN_WIDTH
from server.renderer import PREVIEW_BLACK_RGB, PREVIEW_WHITE_RGB, render_frame, totp_display_codes
from server.storage import Storage


NOW = 1798447510.0


class DisplayQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Storage(Path(self.tmp.name) / "state.json")
        weather = patch("server.app.WeatherService.get_weather", return_value={})
        weather.start()
        self.addCleanup(weather.stop)
        clock = patch("server.renderer.time.time", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.service = TRMNLService(storage=self.storage)

    def test_preview_matches_every_transmitted_pixel(self):
        state = self.storage.snapshot()
        state["totp_accounts"] = [
            {"secret": "JBSWY3DPEHPK3PXP", "issuer": f"Тест {i}", "label": "Демо", "period": 30}
            for i in range(6)
        ]
        state["agent_screen"] = {
            "title": "Проверка", "blocks": [
                {"type": "table", "headers": ["Задача", "Статус"], "rows": [["Проверить экран", "Готово"]]},
                {"type": "text", "text": "Съешь ещё этих мягких французских булок. 0123456789"},
            ],
        }
        for mode in MODES:
            with self.subTest(mode=mode):
                state["active_mode"] = mode
                frame = render_frame(state, {}, now=NOW)
                self.assertEqual(len(frame.raw_bin_bytes), FRAME_BYTES)
                self.assertFalse(any(frame.raw_bin_bytes[PLANE_BYTES:]))
                # Декодируем именно сетевой буфер: 1 = чёрные чернила, MSB слева.
                ink = Image.frombytes("1", (SCREEN_WIDTH, SCREEN_HEIGHT), frame.raw_bin_bytes[:PLANE_BYTES])
                expected = Image.new("RGB", ink.size, PREVIEW_WHITE_RGB)
                expected.paste(PREVIEW_BLACK_RGB, (0, 0), ink)
                preview = Image.open(BytesIO(frame.png_bytes)).convert("RGB")
                self.assertIsNone(ImageChops.difference(expected, preview).getbbox())

    def test_same_pixels_do_not_push_but_explicit_clean_does(self):
        with patch.object(self.service, "push_refresh_to_esp32") as push:
            original = self.service.current_frame().frame_hash
            same = self.service.rebuild_frame()
            self.assertEqual(original, same.frame_hash)
            push.assert_not_called()
            cleaned = self.service.rebuild_frame(force_full=True)
            self.assertEqual(original, cleaned.frame_hash)
            push.assert_called_once_with(cleaned)
            self.assertEqual(cleaned.refresh_mode, "full")

    def test_changed_screen_pushes(self):
        with patch.object(self.service, "push_refresh_to_esp32") as push:
            self.service.switch_mode("weather")
            push.assert_called_once()

    def run_background_tick(self):
        self.service._bg_stop = Mock()
        self.service._bg_stop.wait.side_effect = [False, True]
        self.service._background_tick()

    def test_autohide_seconds_do_not_create_new_device_frame(self):
        self.service._last_totp_codes = totp_display_codes(self.storage.snapshot(), NOW)
        with (
            patch("server.app.time.time", return_value=NOW),
            patch.object(self.storage, "get_active_mode", return_value="2fa"),
            patch.object(self.storage, "get_mode_changed_at", return_value=NOW - 10),
            patch.object(self.storage, "get_totp_auto_hide_sec", return_value=60),
            patch.object(self.service, "rebuild_frame") as render,
        ):
            self.run_background_tick()
            render.assert_not_called()

    def test_totp_frame_is_stable_until_code_changes(self):
        start = int(NOW // 180) * 180
        state = {
            "active_mode": "2fa", "totp_auto_hide_sec": 180,
            "mode_changed_at": start,
            "totp_accounts": [{"secret": "JBSWY3DPEHPK3PXP", "issuer": "Демо", "period": 90}],
        }
        first = render_frame(state, {}, now=start + 1)
        for second in (29, 30, 59, 60, 89):
            with self.subTest(second=second):
                self.assertEqual(first.raw_bin_bytes, render_frame(state, {}, now=start + second).raw_bin_bytes)
        self.assertNotEqual(first.frame_hash, render_frame(state, {}, now=start + 90).frame_hash)

    def test_totp_without_accounts_is_stable(self):
        state = {"active_mode": "2fa", "totp_auto_hide_sec": 0, "totp_accounts": []}
        self.assertEqual(render_frame(state, {}, now=NOW).frame_hash,
                         render_frame(state, {}, now=NOW + 86400).frame_hash)

    def test_background_uses_visible_account_periods(self):
        start = int(NOW // 180) * 180
        for period in (30, 60, 90):
            with self.subTest(period=period):
                state = {
                    "active_mode": "2fa", "totp_auto_hide_sec": 0,
                    "totp_accounts": [
                        {"secret": "JBSWY3DPEHPK3PXP", "issuer": "Демо", "period": period}
                        for _ in range(6)
                    ] + [{"secret": "JBSWY3DPEHPK3PXP", "period": 10}],
                }
                with (
                    patch.object(self.storage, "snapshot", return_value=state),
                    patch.object(self.storage, "get_active_mode", return_value="2fa"),
                    patch.object(self.storage, "get_totp_auto_hide_sec", return_value=0),
                    patch.object(self.service, "push_refresh_to_esp32") as push,
                ):
                    with patch("server.app.time.time", return_value=start + 1):
                        self.service.rebuild_frame(notify=False, push=False)
                    for second in (11, period - 1):
                        with patch("server.app.time.time", return_value=start + second):
                            self.run_background_tick()
                    push.assert_not_called()
                    with patch("server.app.time.time", return_value=start + period):
                        self.run_background_tick()
                    push.assert_called_once()
                    with patch("server.app.time.time", return_value=start + period + 1):
                        self.run_background_tick()
                    push.assert_called_once()

    def test_totp_autohide_still_returns_to_previous_screen(self):
        with (
            patch("server.app.time.time", return_value=NOW),
            patch.object(self.storage, "get_active_mode", return_value="2fa"),
            patch.object(self.storage, "get_mode_changed_at", return_value=NOW - 60),
            patch.object(self.storage, "get_totp_auto_hide_sec", return_value=60),
            patch.object(self.storage, "get_previous_mode", return_value="weather"),
            patch.object(self.storage, "set_mode") as switch,
            patch.object(self.service, "push_refresh_to_esp32"),
        ):
            self.run_background_tick()
            switch.assert_called_once_with("weather", force_full=False, keep_previous=False)

    def test_focus_half_minute_does_not_create_new_device_frame(self):
        self.service._last_focus_push_bucket = 24
        with (
            patch.object(self.storage, "get_active_mode", return_value="focus"),
            patch.object(self.storage, "get_focus", return_value={"active": True, "remaining_sec": 1470}),
            patch.object(self.service, "rebuild_frame") as render,
        ):
            self.run_background_tick()
            render.assert_not_called()

    def test_focus_updates_every_five_seconds_with_partial_device(self):
        with (
            patch.object(self.storage, "get_active_mode", return_value="focus"),
            patch.object(self.storage, "get_device_status", return_value={"online": True, "partial_updates_enabled": True}),
            patch.object(self.storage, "get_focus") as focus,
            patch.object(self.service, "rebuild_frame") as render,
        ):
            for remaining, expected_updates in ((1499, 1), (1498, 1), (1495, 1), (1494, 2), (1493, 2), (1490, 2), (1489, 3)):
                with self.subTest(remaining=remaining):
                    focus.return_value = {"active": True, "remaining_sec": remaining}
                    self.run_background_tick()
                    self.assertEqual(render.call_count, expected_updates)
            render.assert_called_with(refresh_mode="partial", notify=True, push=True)


if __name__ == "__main__":
    unittest.main()
