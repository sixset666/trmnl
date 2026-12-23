"""Потокобезопасное хранилище состояния TRMNL, списков задач и LWW-синхронизации."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
import uuid

from .config import (
    DEVICE_ONLINE_TIMEOUT_SECONDS,
    MAX_LOGS,
    MODES,
    STATE_FILE,
)
from .totp import validate_secret

DEFAULT_LIST_ID = "tasks"


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_time() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _default_lists(ts_ms: int | None = None) -> list[dict[str, Any]]:
    ts = _now_ms() if ts_ms is None else ts_ms
    return [
        {
            "id": DEFAULT_LIST_ID,
            "title": "Задачи",
            "color": "#2564cf",
            "icon": "home",
            "updated_at": ts,
            "deleted": False,
        },
        {
            "id": "list-trmnl",
            "title": "Проект TRMNL",
            "color": "#1f7a54",
            "icon": "layers",
            "updated_at": ts,
            "deleted": False,
        },
    ]


def _normalize_step(step: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(step.get("id") or f"step-{uuid.uuid4().hex[:8]}"),
        "text": str(step.get("text") or "").strip(),
        "done": bool(step.get("done", False)),
    }


def _normalize_list(item: dict[str, Any], *, fallback_ts: int | None = None) -> dict[str, Any]:
    ts = _now_ms() if fallback_ts is None else fallback_ts
    list_id = str(item.get("id") or f"list-{uuid.uuid4().hex[:8]}").strip()
    title = str(item.get("title") or "Список").strip()[:48] or "Список"
    color = str(item.get("color") or "#2564cf").strip()
    if not color.startswith("#") or len(color) not in (4, 7):
        color = "#2564cf"
    try:
        updated_at = int(item.get("updated_at") or ts)
    except (TypeError, ValueError):
        updated_at = ts
    return {
        "id": list_id,
        "title": title,
        "color": color,
        "icon": str(item.get("icon") or "list").strip()[:24],
        "updated_at": updated_at,
        "deleted": bool(item.get("deleted", False)),
    }


def _normalize_todo(item: dict[str, Any], *, fallback_ts: int | None = None) -> dict[str, Any]:
    ts = _now_ms() if fallback_ts is None else fallback_ts
    todo_id = str(item.get("id") or f"todo-{uuid.uuid4().hex[:8]}").strip()
    text = str(item.get("text") or "").strip()
    done = bool(item.get("done", False))
    important = item.get("important")
    if important is None:
        important = item.get("priority") == "high"
    else:
        important = bool(important)
    priority = "high" if important else "normal"
    my_day = bool(item.get("my_day", True))
    raw_due = item.get("due_date")
    due_date = str(raw_due).strip()[:10] if raw_due else None
    if due_date == "":
        due_date = None
    raw_steps = item.get("steps") or []
    steps = [_normalize_step(s) for s in raw_steps if isinstance(s, dict) and str(s.get("text") or "").strip()]
    try:
        updated_at = int(item.get("updated_at") or ts)
    except (TypeError, ValueError):
        updated_at = ts
    list_id = str(item.get("list_id") or DEFAULT_LIST_ID).strip() or DEFAULT_LIST_ID
    return {
        "id": todo_id,
        "list_id": list_id,
        "text": text,
        "note": str(item.get("note") or ""),
        "done": done,
        "important": important,
        "priority": priority,
        "my_day": my_day,
        "due_date": due_date,
        "steps": steps,
        "created_at": str(item.get("created_at") or _now_iso()),
        "updated_at": updated_at,
        "deleted": bool(item.get("deleted", False)),
    }


class TodoProvider(ABC):
    """Абстрактный провайдер задач — заготовка под внешние интеграции."""

    @abstractmethod
    def list_todos(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def add_todo(self, text: str, priority: str = "normal", **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def update_todo(self, todo_id: str, **kwargs: Any) -> dict[str, Any] | None:
        raise NotImplementedError

    @abstractmethod
    def delete_todo(self, todo_id: str) -> bool:
        raise NotImplementedError


def default_state() -> dict[str, Any]:
    """Создаёт стартовое демо-состояние при первом запуске."""
    ts = _now_ms()
    today_str = datetime.now().strftime("%Y-%m-%d")
    return {
        "active_mode": "todo",
        "previous_mode": "todo",
        "mode_changed_at": time.time(),
        "refresh_nonce": 0,
        "force_full_refresh": True,
        "todo_display_filter": "my_day_important",
        "todo_lists": _default_lists(ts),
        "todos": [
            _normalize_todo(
                {
                    "id": "todo-1",
                    "list_id": "list-trmnl",
                    "text": "Собрать корпус для экрана 7.5\" E-Ink",
                    "note": "Проверить посадку платы питания и шлейфа Waveshare",
                    "done": False,
                    "important": True,
                    "my_day": True,
                    "due_date": today_str,
                    "steps": [
                        {"id": "st-1", "text": "Распечатать рамку", "done": True},
                        {"id": "st-2", "text": "Закрепить ESP32 Driver Board", "done": False},
                    ],
                    "updated_at": ts,
                }
            ),
            _normalize_todo(
                {
                    "id": "todo-2",
                    "list_id": "list-trmnl",
                    "text": "Вписать Wi-Fi и IP сервера в config.h",
                    "done": False,
                    "important": True,
                    "my_day": True,
                    "updated_at": ts,
                }
            ),
            _normalize_todo(
                {
                    "id": "todo-3",
                    "list_id": DEFAULT_LIST_ID,
                    "text": "Проверить переключение экранов Ctrl+Alt+1..4",
                    "done": True,
                    "important": False,
                    "my_day": True,
                    "updated_at": ts,
                }
            ),
            _normalize_todo(
                {
                    "id": "todo-4",
                    "list_id": DEFAULT_LIST_ID,
                    "text": "Импортировать свои ключи 2FA (otpauth-migration)",
                    "done": False,
                    "important": False,
                    "my_day": True,
                    "updated_at": ts,
                }
            ),
            _normalize_todo(
                {
                    "id": "todo-5",
                    "list_id": DEFAULT_LIST_ID,
                    "text": "Поставить TRMNL Tasks APK на телефон",
                    "done": False,
                    "important": False,
                    "my_day": True,
                    "updated_at": ts,
                }
            ),
        ],
        "weather": {
            "city": "Москва",
            "lat": 55.7558,
            "lon": 37.6173,
            "units": "C",
        },
        "totp_auto_hide_sec": 60,
        "agent_screen": {
            "title": "АГЕНТ TRMNL",
            "subtitle": "Готов к приёму сводок через MCP",
            "source": "MCP",
            "blocks": [
                {
                    "type": "metrics",
                    "items": [
                        {"label": "ЭНДПОИНТ", "value": "/mcp"},
                        {"label": "ИНСТРУМЕНТЫ", "value": "14"},
                        {"label": "РЕСУРСЫ", "value": "3"},
                    ],
                },
                {
                    "type": "list",
                    "title": "Что можно вывести сюда",
                    "items": [
                        "Утренний брифинг по погоде и задачам",
                        "Статус сборок, серверов или деплоя",
                        "Таблицу, чек-лист или заметку от ИИ-агента",
                    ],
                },
            ],
            "footer_note": "Подключите http://<LAN_IP>:8090/mcp к вашему ИИ-агенту",
            "updated_at": _now_iso(),
            "expires_at": None,
        },
        "ai_config": {
            "provider": "openai_compat",
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key": "",
            "model": "qwen2.5:7b",
            "allow_mcp_2fa_codes": False,
        },
        "totp_accounts": [
            {
                "id": "totp-demo-1",
                "issuer": "GitHub",
                "label": "demo@example.com [ДЕМО]",
                "secret": "JBSWY3DPEHPK3PXP",
                "period": 30,
                "digits": 6,
                "algorithm": "SHA1",
                "is_demo": True,
            },
            {
                "id": "totp-demo-2",
                "issuer": "Google",
                "label": "user@gmail.com [ДЕМО]",
                "secret": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
                "period": 30,
                "digits": 6,
                "algorithm": "SHA1",
                "is_demo": True,
            },
            {
                "id": "totp-demo-3",
                "issuer": "Steam",
                "label": "player_one [ДЕМО]",
                "secret": "MFRGGZDFMZTWQ2LK",
                "period": 30,
                "digits": 6,
                "algorithm": "SHA1",
                "is_demo": True,
            },
        ],
    }


class Storage:
    """Потокобезопасное хранилище состояния, статуса ESP32 и HTTP-логов."""

    def __init__(self, state_file: Path = STATE_FILE) -> None:
        self.state_file = Path(state_file)
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {}
        self._device: dict[str, Any] = {
            "online": False,
            "ip": None,
            "push_port": None,
            "mac": None,
            "rssi": None,
            "free_heap": None,
            "uptime_sec": None,
            "battery_mv": None,
            "last_seen": None,
            "last_seen_ts": 0.0,
            "last_hash": None,
            "firmware_version": None,
            "is_simulator": False,
        }
        self._logs: deque[dict[str, Any]] = deque(maxlen=MAX_LOGS)
        self._load()

    def _migrate_state_unlocked(self, raw: dict[str, Any]) -> bool:
        """Приводит старый state.json к новой схеме MS To Do с tombstone и списками."""
        changed = False
        ts = _now_ms()

        if "todo_display_filter" not in raw:
            raw["todo_display_filter"] = "my_day_important"
            changed = True

        lists_raw = raw.get("todo_lists")
        if not isinstance(lists_raw, list) or not lists_raw:
            raw["todo_lists"] = _default_lists(ts)
            changed = True
        else:
            norm_lists = [_normalize_list(x, fallback_ts=ts) for x in lists_raw if isinstance(x, dict)]
            if not any(lst["id"] == DEFAULT_LIST_ID for lst in norm_lists):
                norm_lists.insert(0, _default_lists(ts)[0])
                changed = True
            raw["todo_lists"] = norm_lists

        todos_raw = raw.get("todos")
        if isinstance(todos_raw, list):
            norm_todos = []
            for item in todos_raw:
                if not isinstance(item, dict):
                    continue
                if "updated_at" not in item or "important" not in item or "my_day" not in item or "deleted" not in item:
                    changed = True
                norm_todos.append(_normalize_todo(item, fallback_ts=ts))
            raw["todos"] = norm_todos
        else:
            raw["todos"] = []
            changed = True

        if raw.get("active_mode") not in MODES:
            raw["active_mode"] = "todo"
            changed = True
        if raw.get("previous_mode") not in MODES:
            raw["previous_mode"] = "todo"
            changed = True

        if not isinstance(raw.get("agent_screen"), dict):
            raw["agent_screen"] = deepcopy(default_state()["agent_screen"])
            changed = True
        if not isinstance(raw.get("ai_config"), dict):
            raw["ai_config"] = deepcopy(default_state()["ai_config"])
            changed = True
        else:
            def_ai = default_state()["ai_config"]
            for k, v in def_ai.items():
                if k not in raw["ai_config"]:
                    raw["ai_config"][k] = v
                    changed = True
        return changed

    def _load(self) -> None:
        with self._lock:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            if self.state_file.exists():
                try:
                    raw = json.loads(self.state_file.read_text(encoding="utf-8"))
                    merged = default_state()
                    merged.update(raw)
                    migrated = self._migrate_state_unlocked(merged)
                    self._state = merged
                    if migrated:
                        self._save_unlocked()
                    return
                except (OSError, json.JSONDecodeError):
                    pass
            self._state = default_state()
            self._save_unlocked()

    def _save_unlocked(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_file.with_suffix(".json.tmp")
        payload = json.dumps(self._state, ensure_ascii=False, indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.state_file)

    def snapshot(self) -> dict[str, Any]:
        """Возвращает глубокую копию состояния (включая актуальный статус device)."""
        with self._lock:
            data = deepcopy(self._state)
            data["device"] = self.get_device_status()
            return data

    def get_active_mode(self) -> str:
        with self._lock:
            return self._state["active_mode"]

    def get_previous_mode(self) -> str:
        with self._lock:
            prev = self._state.get("previous_mode", "todo")
            return prev if prev != "2fa" else "todo"

    def get_mode_changed_at(self) -> float:
        with self._lock:
            return float(self._state.get("mode_changed_at", 0.0))

    def get_totp_auto_hide_sec(self) -> int:
        with self._lock:
            return int(self._state.get("totp_auto_hide_sec", 60))

    def set_mode(
        self,
        mode: str,
        *,
        force_full: bool = False,
        keep_previous: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            current = self._state["active_mode"]
            if mode == "next":
                idx = MODES.index(current) if current in MODES else 0
                target = MODES[(idx + 1) % len(MODES)]
            elif mode == "prev":
                idx = MODES.index(current) if current in MODES else 0
                target = MODES[(idx - 1) % len(MODES)]
            elif mode == "refresh":
                target = current
                force_full = True
            elif mode in MODES:
                target = mode
            else:
                raise ValueError(f"Неизвестный режим: {mode}")

            if keep_previous and target != current and current != "2fa":
                self._state["previous_mode"] = current
            self._state["active_mode"] = target
            self._state["mode_changed_at"] = time.time()
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._state["force_full_refresh"] = bool(force_full or target != current)
            self._save_unlocked()
            return deepcopy(self._state)

    def clear_force_full(self) -> None:
        with self._lock:
            if self._state.get("force_full_refresh"):
                self._state["force_full_refresh"] = False
                self._save_unlocked()

    def bump_refresh(self, *, force_full: bool = False) -> None:
        with self._lock:
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            if force_full:
                self._state["force_full_refresh"] = True
            self._save_unlocked()

    # --- Фильтр показа задач на E-Ink ---
    def get_todo_display_filter(self) -> str:
        with self._lock:
            return str(self._state.get("todo_display_filter") or "my_day_important")

    def set_todo_display_filter(self, value: str) -> str:
        cleaned = (value or "").strip()
        allowed_static = ("my_day_important", "my_day", "all")
        with self._lock:
            if cleaned not in allowed_static:
                if cleaned.startswith("list:"):
                    target_id = cleaned[5:]
                    if not any(lst["id"] == target_id and not lst.get("deleted") for lst in self._state.get("todo_lists", [])):
                        raise ValueError("Указанный список задач не найден")
                else:
                    raise ValueError(f"Неизвестный фильтр отображения: {cleaned}")
            self._state["todo_display_filter"] = cleaned
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
            return cleaned

    # --- Списки задач ---
    def list_todo_lists(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = self._state.get("todo_lists", [])
            if include_deleted:
                return deepcopy(items)
            return deepcopy([x for x in items if not x.get("deleted")])

    def add_todo_list(self, title: str, color: str = "#2564cf", icon: str = "list") -> dict[str, Any]:
        cleaned = (title or "").strip()
        if not cleaned:
            raise ValueError("Название списка не может быть пустым")
        item = _normalize_list(
            {
                "id": f"list-{uuid.uuid4().hex[:8]}",
                "title": cleaned,
                "color": color,
                "icon": icon,
                "updated_at": _now_ms(),
                "deleted": False,
            }
        )
        with self._lock:
            self._state.setdefault("todo_lists", []).append(item)
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
        return deepcopy(item)

    # --- To-Do ---
    def list_todos(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            items = self._state.get("todos", [])
            if include_deleted:
                return deepcopy(items)
            return deepcopy([t for t in items if not t.get("deleted")])

    def add_todo(
        self,
        text: str,
        priority: str = "normal",
        *,
        list_id: str = DEFAULT_LIST_ID,
        note: str = "",
        important: bool | None = None,
        my_day: bool = True,
        due_date: str | None = None,
        steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("Текст задачи не может быть пустым")
        is_imp = (priority == "high") if important is None else bool(important)
        item = _normalize_todo(
            {
                "id": f"todo-{uuid.uuid4().hex[:8]}",
                "list_id": list_id or DEFAULT_LIST_ID,
                "text": cleaned,
                "note": note,
                "done": False,
                "important": is_imp,
                "priority": "high" if is_imp else "normal",
                "my_day": bool(my_day),
                "due_date": due_date,
                "steps": steps or [],
                "created_at": _now_iso(),
                "updated_at": _now_ms(),
                "deleted": False,
            }
        )
        with self._lock:
            self._state.setdefault("todos", []).insert(0, item)
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
        return deepcopy(item)

    def update_todo(
        self,
        todo_id: str,
        *,
        text: str | None = None,
        note: str | None = None,
        done: bool | None = None,
        priority: str | None = None,
        important: bool | None = None,
        my_day: bool | None = None,
        due_date: str | None = None,
        clear_due_date: bool = False,
        list_id: str | None = None,
        steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            for item in self._state.get("todos", []):
                if item["id"] == todo_id and not item.get("deleted"):
                    if text is not None:
                        cleaned = text.strip()
                        if not cleaned:
                            raise ValueError("Текст задачи не может быть пустым")
                        item["text"] = cleaned
                    if note is not None:
                        item["note"] = str(note)
                    if done is not None:
                        item["done"] = bool(done)
                    if important is not None:
                        item["important"] = bool(important)
                        item["priority"] = "high" if item["important"] else "normal"
                    elif priority in ("high", "normal"):
                        item["priority"] = priority
                        item["important"] = priority == "high"
                    if my_day is not None:
                        item["my_day"] = bool(my_day)
                    if clear_due_date:
                        item["due_date"] = None
                    elif due_date is not None:
                        item["due_date"] = str(due_date).strip()[:10] or None
                    if list_id is not None and str(list_id).strip():
                        item["list_id"] = str(list_id).strip()
                    if steps is not None and isinstance(steps, list):
                        item["steps"] = [_normalize_step(s) for s in steps if isinstance(s, dict) and str(s.get("text") or "").strip()]
                    item["updated_at"] = _now_ms()
                    self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
                    self._save_unlocked()
                    return deepcopy(item)
            return None

    def delete_todo(self, todo_id: str) -> bool:
        """Мягкое удаление (tombstone), чтобы оффлайн-клиенты получили удаление при синхре."""
        with self._lock:
            for item in self._state.get("todos", []):
                if item["id"] == todo_id and not item.get("deleted"):
                    item["deleted"] = True
                    item["updated_at"] = _now_ms()
                    self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
                    self._save_unlocked()
                    return True
            return False

    # --- LWW-синхронизация с клиентами Desktop / Android ---
    def merge_sync(
        self,
        client_todos: list[dict[str, Any]] | None = None,
        client_lists: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        changed = False
        accepted_todo_ids: list[str] = []
        accepted_list_ids: list[str] = []

        with self._lock:
            # 1. Списки
            lists_by_id = {x["id"]: x for x in self._state.get("todo_lists", [])}
            for raw_lst in client_lists or []:
                if not isinstance(raw_lst, dict) or not raw_lst.get("id"):
                    continue
                incoming = _normalize_list(raw_lst)
                lid = incoming["id"]
                existing = lists_by_id.get(lid)
                if existing is None or incoming["updated_at"] >= int(existing.get("updated_at", 0)):
                    lists_by_id[lid] = incoming
                    accepted_list_ids.append(lid)
                    changed = True

            # Гарантируем, что базовый список всегда есть
            if DEFAULT_LIST_ID not in lists_by_id:
                lists_by_id[DEFAULT_LIST_ID] = _default_lists()[0]
                changed = True

            self._state["todo_lists"] = list(lists_by_id.values())

            # 2. Задачи
            todos_by_id = {t["id"]: t for t in self._state.get("todos", [])}
            for raw_todo in client_todos or []:
                if not isinstance(raw_todo, dict) or not raw_todo.get("id"):
                    continue
                if not str(raw_todo.get("text") or "").strip() and not raw_todo.get("deleted"):
                    continue
                incoming = _normalize_todo(raw_todo)
                tid = incoming["id"]
                existing = todos_by_id.get(tid)
                if existing is None or incoming["updated_at"] >= int(existing.get("updated_at", 0)):
                    todos_by_id[tid] = incoming
                    accepted_todo_ids.append(tid)
                    changed = True

            # Сортируем по updated_at убыванию для аккуратного отображения
            merged_todos = list(todos_by_id.values())
            merged_todos.sort(key=lambda t: int(t.get("updated_at", 0)), reverse=True)
            self._state["todos"] = merged_todos

            if changed:
                self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
                self._save_unlocked()

            return {
                "changed": changed,
                "server_time_ms": _now_ms(),
                "accepted_todo_ids": accepted_todo_ids,
                "accepted_list_ids": accepted_list_ids,
                "todos": deepcopy(self._state["todos"]),
                "lists": deepcopy(self._state["todo_lists"]),
            }

    # --- Погода ---
    def get_weather_config(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self._state.get("weather", {}))

    def set_weather_config(
        self,
        city: str,
        lat: float,
        lon: float,
        units: str = "C",
    ) -> dict[str, Any]:
        with self._lock:
            self._state["weather"] = {
                "city": city.strip(),
                "lat": float(lat),
                "lon": float(lon),
                "units": "F" if units == "F" else "C",
            }
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
            return deepcopy(self._state["weather"])

    # --- 2FA (TOTP) ---
    def list_totp_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._state.get("totp_accounts", []))

    def add_totp_account(
        self,
        *,
        issuer: str,
        label: str,
        secret: str,
        period: int = 30,
        digits: int = 6,
        algorithm: str = "SHA1",
    ) -> dict[str, Any]:
        cleaned_secret = validate_secret(secret)
        item = {
            "id": f"totp-{uuid.uuid4().hex[:8]}",
            "issuer": (issuer or "Сервис").strip()[:32],
            "label": (label or "").strip()[:48],
            "secret": cleaned_secret,
            "period": int(period),
            "digits": int(digits),
            "algorithm": (algorithm or "SHA1").upper(),
            "is_demo": False,
        }
        with self._lock:
            self._state.setdefault("totp_accounts", []).append(item)
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
        return deepcopy(item)

    def import_totp_accounts(
        self,
        accounts: list[dict[str, Any]],
        *,
        skip_duplicates: bool = True,
        remove_demo: bool = False,
    ) -> dict[str, int]:
        added = 0
        skipped = 0
        removed_demo = 0
        with self._lock:
            existing = self._state.setdefault("totp_accounts", [])
            if remove_demo:
                kept = [a for a in existing if not a.get("is_demo")]
                removed_demo = len(existing) - len(kept)
                existing[:] = kept

            known_secrets = {a.get("secret", "").upper() for a in existing}
            for raw in accounts:
                try:
                    cleaned_secret = validate_secret(str(raw.get("secret") or ""))
                except ValueError:
                    skipped += 1
                    continue
                if skip_duplicates and cleaned_secret in known_secrets:
                    skipped += 1
                    continue
                item = {
                    "id": f"totp-{uuid.uuid4().hex[:8]}",
                    "issuer": (str(raw.get("issuer") or "Сервис")).strip()[:32],
                    "label": (str(raw.get("label") or "")).strip()[:48],
                    "secret": cleaned_secret,
                    "period": int(raw.get("period") or 30),
                    "digits": int(raw.get("digits") or 6),
                    "algorithm": (str(raw.get("algorithm") or "SHA1")).upper(),
                    "is_demo": False,
                }
                existing.append(item)
                known_secrets.add(cleaned_secret)
                added += 1

            if added or removed_demo:
                self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
                self._save_unlocked()

        return {"added": added, "skipped": skipped, "removed_demo": removed_demo}

    def delete_totp_account(self, account_id: str) -> bool:
        with self._lock:
            items = self._state.get("totp_accounts", [])
            new_items = [a for a in items if a["id"] != account_id]
            if len(new_items) == len(items):
                return False
            self._state["totp_accounts"] = new_items
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
            return True

    def set_totp_auto_hide_sec(self, seconds: int) -> int:
        val = max(0, min(600, int(seconds)))
        with self._lock:
            self._state["totp_auto_hide_sec"] = val
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
            return val

    # --- Экран [5] АГЕНТ (MCP) ---
    def get_agent_screen(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self._state.get("agent_screen") or default_state()["agent_screen"])

    def set_agent_screen(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Валидирует и сохраняет содержимое 5-го экрана «Агент»."""
        title = str(payload.get("title") or "АГЕНТ TRMNL").strip()[:48] or "АГЕНТ TRMNL"
        subtitle = str(payload.get("subtitle") or "").strip()[:96]
        source = str(payload.get("source") or "MCP").strip()[:16] or "MCP"
        footer_note = str(payload.get("footer_note") or "").strip()[:100]

        raw_blocks = payload.get("blocks")
        blocks: list[dict[str, Any]] = []
        if isinstance(raw_blocks, list):
            for blk in raw_blocks[:6]:
                if not isinstance(blk, dict):
                    continue
                btype = str(blk.get("type") or "text").strip().lower()
                btitle = str(blk.get("title") or "").strip()[:48]
                if btype == "metrics":
                    items = []
                    for it in (blk.get("items") or [])[:4]:
                        if isinstance(it, dict):
                            items.append(
                                {
                                    "label": str(it.get("label") or "").strip()[:24],
                                    "value": str(it.get("value") or "").strip()[:20],
                                }
                            )
                    if items:
                        blocks.append({"type": "metrics", "title": btitle, "items": items})
                elif btype in ("list", "checklist"):
                    items = []
                    for it in (blk.get("items") or [])[:8]:
                        if btype == "checklist" and isinstance(it, dict):
                            items.append(
                                {
                                    "text": str(it.get("text") or "").strip()[:96],
                                    "done": bool(it.get("done", False)),
                                }
                            )
                        else:
                            txt = str(it.get("text") if isinstance(it, dict) else it).strip()[:96]
                            if txt:
                                items.append({"text": txt, "done": bool(it.get("done", False))} if btype == "checklist" else txt)
                    if items:
                        blocks.append({"type": btype, "title": btitle, "items": items})
                elif btype == "table":
                    headers = [str(h)[:24] for h in (blk.get("headers") or [])[:4]]
                    rows = []
                    for row in (blk.get("rows") or [])[:6]:
                        if isinstance(row, list):
                            rows.append([str(c)[:32] for c in row[:4]])
                    if headers or rows:
                        blocks.append({"type": "table", "title": btitle, "headers": headers, "rows": rows})
                else:
                    text = str(blk.get("text") or "").strip()[:600]
                    if text:
                        blocks.append({"type": "text", "title": btitle, "text": text})

        ttl_raw = payload.get("ttl_sec")
        expires_at: float | None = None
        if ttl_raw is not None and str(ttl_raw).strip() != "":
            try:
                ttl_sec = int(ttl_raw)
                if ttl_sec > 0:
                    expires_at = time.time() + min(ttl_sec, 86400)
            except (TypeError, ValueError):
                expires_at = None

        screen = {
            "title": title,
            "subtitle": subtitle,
            "source": source,
            "blocks": blocks,
            "footer_note": footer_note,
            "updated_at": _now_iso(),
            "expires_at": expires_at,
        }
        with self._lock:
            self._state["agent_screen"] = screen
            self._state["refresh_nonce"] = int(self._state.get("refresh_nonce", 0)) + 1
            self._save_unlocked()
        return deepcopy(screen)

    # --- Конфигурация AI-шлюза ---
    def get_ai_config(self, *, mask_key: bool = False) -> dict[str, Any]:
        with self._lock:
            cfg = deepcopy(self._state.get("ai_config") or default_state()["ai_config"])
        if mask_key:
            raw_key = str(cfg.get("api_key") or "")
            cfg["has_api_key"] = bool(raw_key)
            cfg["api_key_masked"] = (raw_key[:4] + "…" + raw_key[-4:]) if len(raw_key) > 10 else ("••••" if raw_key else "")
            cfg.pop("api_key", None)
        return cfg

    def set_ai_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = dict(self._state.get("ai_config") or default_state()["ai_config"])
            provider = str(patch.get("provider") or cfg.get("provider") or "openai_compat").strip()
            if provider not in ("openai_compat", "gemini"):
                raise ValueError("Неизвестный провайдер LLM (ожидается openai_compat или gemini)")
            cfg["provider"] = provider

            if "base_url" in patch:
                cfg["base_url"] = str(patch.get("base_url") or "").strip().rstrip("/")
            if "model" in patch:
                cfg["model"] = str(patch.get("model") or "").strip()
            if "allow_mcp_2fa_codes" in patch:
                cfg["allow_mcp_2fa_codes"] = bool(patch.get("allow_mcp_2fa_codes"))

            keep_key = bool(patch.get("keep_api_key", False))
            if "api_key" in patch:
                new_key = str(patch.get("api_key") or "").strip()
                if new_key:
                    cfg["api_key"] = new_key
                elif not keep_key:
                    cfg["api_key"] = ""

            self._state["ai_config"] = cfg
            self._save_unlocked()
        return self.get_ai_config(mask_key=True)

    # --- Статус ESP32 ---
    def update_device(self, payload: dict[str, Any], remote_ip: str | None = None) -> dict[str, Any]:
        with self._lock:
            now_ts = time.time()
            self._device["ip"] = payload.get("ip") or remote_ip or self._device.get("ip")
            if payload.get("push_port") is not None:
                try:
                    self._device["push_port"] = int(payload["push_port"])
                except (TypeError, ValueError):
                    pass
            if payload.get("mac"):
                self._device["mac"] = str(payload["mac"])
            if payload.get("rssi") is not None:
                self._device["rssi"] = payload["rssi"]
            if payload.get("free_heap") is not None:
                self._device["free_heap"] = payload["free_heap"]
            if payload.get("uptime_sec") is not None:
                self._device["uptime_sec"] = payload["uptime_sec"]
            if payload.get("battery_mv") is not None:
                self._device["battery_mv"] = payload["battery_mv"]
            if payload.get("last_hash") is not None:
                self._device["last_hash"] = str(payload["last_hash"])
            if payload.get("firmware"):
                self._device["firmware_version"] = str(payload["firmware"])
            self._device["is_simulator"] = bool(payload.get("simulator", False))
            self._device["last_seen"] = _now_iso()
            self._device["last_seen_ts"] = now_ts
            return self.get_device_status()

    def get_device_status(self) -> dict[str, Any]:
        with self._lock:
            status = dict(self._device)
            age = time.time() - float(status.get("last_seen_ts", 0.0))
            status["online"] = status.get("last_seen_ts", 0.0) > 0 and age <= DEVICE_ONLINE_TIMEOUT_SECONDS
            status["seconds_ago"] = round(age, 1) if status.get("last_seen_ts", 0.0) > 0 else None
            return status

    # --- Логи ---
    def add_log(
        self,
        direction: str,
        method: str,
        path: str,
        status: int | str = 200,
        detail: str = "",
    ) -> dict[str, Any]:
        entry = {
            "id": uuid.uuid4().hex[:8],
            "time": _now_time(),
            "direction": direction,
            "method": method,
            "path": path,
            "status": status,
            "detail": detail,
        }
        with self._lock:
            self._logs.appendleft(entry)
        return entry

    def list_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._logs)


class LocalTodoProvider(TodoProvider):
    """Локальная реализация To-Do поверх Storage."""

    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    def list_todos(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        return self._storage.list_todos(include_deleted=include_deleted)

    def add_todo(self, text: str, priority: str = "normal", **kwargs: Any) -> dict[str, Any]:
        return self._storage.add_todo(text, priority=priority, **kwargs)

    def update_todo(self, todo_id: str, **kwargs: Any) -> dict[str, Any] | None:
        return self._storage.update_todo(todo_id, **kwargs)

    def delete_todo(self, todo_id: str) -> bool:
        return self._storage.delete_todo(todo_id)
