"""Отдельные данные, кадры, события и фоновые задачи для каждого владельца экрана."""

import json
from pathlib import Path
import threading

from .accounts import Accounts
from .config import detect_lan_ip
from .storage import Storage, default_state


class ServiceRegistry:
    def __init__(self, port: int, directory: Path, start_bg: bool):
        self.port = port
        self.lan_ip = detect_lan_ip()
        self.directory = directory
        self.accounts = Accounts(directory)
        self.start_bg = start_bg
        self._lock = threading.RLock()
        self._services = {}

    def for_user(self, user):
        from .app import TRMNLService
        with self._lock:
            if user["id"] not in self._services:
                path = self.directory / "users" / user["id"] / "state.json"
                if not path.exists():
                    state = default_state()
                    state.update(todos=[], todo_lists=[state["todo_lists"][0]], totp_accounts=[],
                                 stats={"total_completed": 0, "completed_dates": [], "best_streak": 0})
                    state["agent_screen"]["blocks"] = []
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
                service = TRMNLService(port=self.port, storage=Storage(path))
                service.device_token = user["device_token"]
                self._services[user["id"]] = service
                if self.start_bg:
                    service.start_background_loop()
            return self._services[user["id"]]

    def stop_background_loop(self):
        with self._lock:
            for service in self._services.values():
                service.stop_background_loop()
