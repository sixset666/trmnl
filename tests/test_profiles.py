"""Изоляция профилей через реальные Flask-маршруты, без рабочего сервера и платы."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from server.app import create_app


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        weather = patch("server.app.WeatherService.get_weather", return_value={})
        weather.start()
        self.addCleanup(weather.stop)
        self.app, self.registry = create_app(data_dir=Path(self.tmp.name), start_bg=False)
        self.client = self.app.test_client(use_cookies=False)
        self.a = self.create("Александр")
        self.b = self.create("Борис")

    def create(self, name):
        response = self.client.post("/api/profiles/create", json={"name": name})
        self.assertEqual(response.status_code, 200)
        return response.json

    def headers(self, profile):
        return {"Authorization": "Bearer " + profile["token"]}

    def call(self, profile, path, method="GET", json=None):
        return self.client.open(path, method=method, json=json, headers=self.headers(profile))

    def add_task(self, profile, text):
        response = self.call(profile, "/api/todos", "POST", {"text": text, "my_day": True, "important": True})
        self.assertEqual(response.status_code, 201)
        return self.call(profile, "/api/todos").json["todos"][0]

    def test_unauthenticated_api_frames_events_and_mcp_are_closed(self):
        for path in ["/api/state", "/api/todos", "/api/2fa", "/api/logs", "/api/events",
                     "/api/device/frame.bin", "/api/device/frame.png", "/mcp"]:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)
        for path in ["/api/mode", "/api/sync", "/api/device/heartbeat"]:
            self.assertEqual(self.client.post(path, json={}).status_code, 401)
        self.assertNotIn("active_mode", self.client.get("/api/ping").json)
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_data_and_mutations_are_scoped_even_with_forged_ids(self):
        task = self.add_task(self.a, "Только Александр")
        self.assertEqual(self.call(self.b, "/api/todos").json["todos"], [])
        self.assertEqual(self.call(self.b, f"/api/todos/{task['id']}", "PATCH", {"text": "Чужое"}).status_code, 404)
        self.assertEqual(self.call(self.b, f"/api/todos/{task['id']}", "DELETE").status_code, 404)
        forged = dict(task, text="Своя копия Бориса", updated_at=task["updated_at"] + 10000)
        response = self.call(self.b, "/api/sync", "POST", {"user_id": self.a["user"]["id"],
                             "profile_id": self.a["user"]["id"], "todos": [forged], "lists": []})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["profile_id"], self.b["user"]["id"])
        self.assertEqual(self.call(self.a, "/api/todos").json["todos"][0]["text"], "Только Александр")
        self.assertEqual(self.call(self.b, "/api/todos").json["todos"][0]["text"], "Своя копия Бориса")

    def test_modes_focus_secrets_logs_and_events_are_separate(self):
        self.add_task(self.a, "Личная задача")
        self.call(self.a, "/api/focus/start", "POST", {"work_min": 25})
        self.assertFalse(self.call(self.b, "/api/focus").json["focus"]["active"])
        self.assertEqual(self.call(self.b, "/api/state").json["active_mode"], "todo")
        self.assertEqual(self.call(self.b, "/api/2fa").json["accounts"], [])
        self.assertNotIn("Личная задача", str(self.call(self.b, "/api/logs").json))
        ua = self.registry.accounts.authenticate(self.a["token"])
        ub = self.registry.accounts.authenticate(self.b["token"])
        sa, sb = self.registry.for_user(ua), self.registry.for_user(ub)
        qa, qb = sa.sse.subscribe(), sb.sse.subscribe()
        self.call(self.a, "/api/mode", "POST", {"mode": "weather"})
        self.assertFalse(qa.empty())
        self.assertTrue(qb.empty())
        sa.sse.unsubscribe(qa)
        sb.sse.unsubscribe(qb)

    def test_device_key_reads_only_its_frame_and_cannot_read_user_api(self):
        self.add_task(self.a, "Кадр Александра")
        key = self.call(self.a, "/api/account/device").json["device_token"]
        headers = {"Authorization": f"Bearer {key}"}
        self.assertEqual(self.client.get("/api/todos", headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/api/sync", headers=headers, json={}).status_code, 401)
        self.assertEqual(self.client.get("/mcp", headers=headers).status_code, 401)
        frame = self.client.get("/api/device/frame.bin", headers=headers)
        self.assertEqual(frame.headers["X-Profile-ID"], self.a["user"]["id"])
        self.assertEqual(frame.data, self.call(self.a, "/api/device/frame.bin").data)
        self.assertNotEqual(frame.headers["X-Frame-Hash"], self.call(self.b, "/api/device/frame.bin").headers["X-Frame-Hash"])
        result = self.client.post("/api/device/heartbeat", headers=headers,
            json={"ip": "203.0.113.10", "push_port": 80, "mac": "test-a"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["profile_id"], self.a["user"]["id"])
        a_service = self.registry.for_user(self.registry.accounts.authenticate(self.a["token"]))
        self.assertEqual(a_service.storage.get_device_status()["ip"], "127.0.0.1")
        self.assertFalse(self.registry.for_user(self.registry.accounts.authenticate(self.b["token"])).storage.get_device_status()["online"])

    def test_profile_selection_and_restart_keep_data_without_global_listing(self):
        self.add_task(self.a, "Сохранено")
        _, restarted = create_app(data_dir=Path(self.tmp.name), start_bg=False)
        user = restarted.accounts.authenticate(self.a["token"])
        self.assertEqual(restarted.for_user(user).todos.list_todos()[0]["text"], "Сохранено")
        self.assertEqual(self.client.post("/api/profiles/select", json={"token": "invalid"}).status_code, 401)
        browser = self.app.test_client()
        self.assertEqual(browser.post("/api/profiles/select", json={"token": self.a["token"]}).status_code, 200)
        self.assertEqual(browser.get("/api/todos").json["todos"][0]["text"], "Сохранено")
        browser.post("/api/profiles/select", json={"token": self.b["token"]})
        self.assertEqual(browser.get("/api/todos").json["todos"], [])
        stale_headers = {"X-Profile-ID": self.a["user"]["id"]}
        self.assertEqual(browser.post("/api/todos", headers=stale_headers, json={"text": "Из старой вкладки"}).status_code, 409)
        self.assertEqual(browser.get("/api/device/frame.png?profile_id=" + self.a["user"]["id"]).status_code, 409)
        self.assertEqual(browser.get("/api/todos").json["todos"], [])
        self.assertEqual(browser.post("/api/mode", json={"mode": "2fa"}, headers={"Origin": "http://foreign.test"}).status_code, 403)

    def test_legacy_migration_copies_only_to_explicit_owner(self):
        import json
        from tools.migrate_legacy_profile import migrate
        source = Path(self.tmp.name) / "state.json"
        original = {"todos": [{"id": "old", "text": "Прежняя личная задача"}], "totp_accounts": []}
        source.write_text(json.dumps(original), encoding="utf-8")
        result = json.loads(migrate(Path(self.tmp.name), "Основной").read_text(encoding="utf-8"))
        owner = self.registry.accounts.authenticate(result["profile_token"])
        self.assertEqual(self.registry.for_user(owner).todos.list_todos()[0]["text"], "Прежняя личная задача")
        self.assertEqual(self.call(self.a, "/api/todos").json["todos"], [])
        self.assertEqual(json.loads(source.read_text(encoding="utf-8")), original)
        with self.assertRaises(ValueError):
            migrate(Path(self.tmp.name), "Ещё один")


if __name__ == "__main__":
    unittest.main()
