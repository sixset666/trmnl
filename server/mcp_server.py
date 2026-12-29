"""Встроенный MCP-сервер TRMNL (Streamable HTTP, JSON-RPC 2.0).

Поддерживает протоколы 2025-03-26 и 2024-11-05:
- tools/list, tools/call (16 инструментов управления экраном, задачами, погодой и 2FA)
- resources/list, resources/read (3 ресурса)
- prompts/list, prompts/get (2 промпта)
"""

from __future__ import annotations

import base64
import json
from typing import Any

from .config import APP_VERSION, MODE_LABELS, MODES
from .totp import format_code, generate_totp
from .weather import geocode_city

PROTOCOL_VERSION = "2025-03-26"
SERVER_NAME = "trmnl-eink"
SERVER_VERSION = APP_VERSION

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "list_tasks",
        "description": "Возвращает список задач Microsoft To Do из TRMNL с фильтрацией и поиском.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {
                    "type": "string",
                    "enum": ["all", "my_day", "important", "planned", "pending", "done"],
                    "description": "Фильтр выборки задач (по умолчанию all).",
                },
                "list_id": {"type": "string", "description": "ID пользовательского списка (опционально)."},
                "query": {"type": "string", "description": "Подстрока поиска по названию, заметке или шагам."},
            },
        },
    },
    {
        "name": "create_task",
        "description": "Создаёт новую задачу (синхронизируется на Windows, Android и E-Ink экран).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Текст задачи."},
                "important": {"type": "boolean", "description": "Отметить как важную (★)."},
                "my_day": {"type": "boolean", "description": "Добавить в «Мой день» (по умолчанию true)."},
                "due_date": {"type": "string", "description": "Срок в формате YYYY-MM-DD."},
                "note": {"type": "string", "description": "Подробная заметка к задаче."},
                "list_id": {"type": "string", "description": "ID списка (по умолчанию 'tasks')."},
                "steps": {
                    "type": "array",
                    "description": "Начальные шаги/подзадачи.",
                    "items": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}, "done": {"type": "boolean"}},
                        "required": ["text"],
                    },
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "update_task",
        "description": "Обновляет поля существующей задачи (текст, выполнена, важность, Мой день, срок, заметка, список, шаги).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "ID задачи."},
                "text": {"type": "string"},
                "done": {"type": "boolean"},
                "important": {"type": "boolean"},
                "my_day": {"type": "boolean"},
                "due_date": {"type": ["string", "null"], "description": "YYYY-MM-DD или null для очистки."},
                "note": {"type": "string"},
                "list_id": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "text": {"type": "string"},
                            "done": {"type": "boolean"},
                        },
                        "required": ["text"],
                    },
                },
            },
            "required": ["id"],
        },
    },
    {
        "name": "delete_task",
        "description": "Удаляет задачу (мягкое удаление tombstone для корректной синхронизации).",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "ID задачи."}},
            "required": ["id"],
        },
    },
    {
        "name": "add_task_step",
        "description": "Добавляет шаг (подзадачу) к существующей задаче.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "ID задачи."},
                "text": {"type": "string", "description": "Текст шага."},
                "done": {"type": "boolean", "description": "Выполнен ли шаг (по умолчанию false)."},
            },
            "required": ["task_id", "text"],
        },
    },
    {
        "name": "list_todo_lists",
        "description": "Возвращает все списки задач (категории).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_todo_list",
        "description": "Создаёт новый пользовательский список задач.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Название списка."},
                "color": {"type": "string", "description": "HEX-цвет акцента, например #1f7a54."},
            },
            "required": ["title"],
        },
    },
    {
        "name": "switch_screen",
        "description": "Переключает активный экран 7.5\" E-Ink дисплея (и отправляет push на ESP32).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["todo", "weather", "2fa", "dashboard", "agent", "focus", "next", "prev", "refresh"],
                    "description": "Целевой экран или команда навигации.",
                },
                "force_full": {"type": "boolean", "description": "Сделать полную перерисовку (очистка E-Ink)."},
            },
            "required": ["mode"],
        },
    },
    {
        "name": "set_todo_display_filter",
        "description": "Выбирает, какие задачи выводить на экран E-Ink в режиме «Задачи».",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {
                    "type": "string",
                    "description": "Одно из: my_day_important, my_day, all, или list:<id>.",
                }
            },
            "required": ["filter"],
        },
    },
    {
        "name": "push_agent_screen",
        "description": (
            "Добавляет сообщение в сохраняемую очередь экрана [5] АГЕНТ (880x528). "
            "Открытая карточка не вытесняется. Следующие идут по приоритету, затем FIFO; прочитанные остаются в истории. "
            "Поддерживает блоки: metrics, text, list, checklist, table."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Заголовок экрана (до 48 символов)."},
                "subtitle": {"type": "string", "description": "Краткий подзаголовок."},
                "source": {"type": "string", "description": "Короткий бейдж источника (например MCP, BRIEFING, CI)."},
                "blocks": {
                    "type": "array",
                    "description": "Блоки контента сверху вниз.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": ["metrics", "text", "list", "checklist", "table"]},
                            "title": {"type": "string"},
                            "text": {"type": "string"},
                            "items": {"type": "array"},
                            "headers": {"type": "array", "items": {"type": "string"}},
                            "rows": {"type": "array"},
                        },
                        "required": ["type"],
                    },
                },
                "footer_note": {"type": "string", "description": "Строка внизу над статус-баром."},
                "priority": {"type": "string", "enum": ["normal", "high", "urgent"], "description": "Приоритет в очереди: обычный, важный или срочный. По умолчанию normal."},
                "ttl_sec": {"type": "integer", "minimum": 0, "maximum": 86400, "description": "Время показа с момента открытия карточки; 0 = до прочтения вручную. Затем следующая карточка или возврат на прошлую страницу."},
                "switch_now": {"type": "boolean", "description": "Сразу переключить экран на [5] АГЕНТ (по умолчанию true)."},
            },
            "required": ["title", "blocks"],
        },
    },
    {
        "name": "list_agent_messages",
        "description": "Возвращает текущую карточку, очередь по приоритетам и страницу истории сообщений текущего профиля.",
        "inputSchema": {"type": "object", "properties": {
            "offset": {"type": "integer", "minimum": 0, "description": "Смещение истории"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Размер страницы истории, по умолчанию 20"}}},
    },
    {
        "name": "acknowledge_agent_message",
        "description": "По просьбе пользователя отмечает сообщение прочитанным, сохраняет его в истории и открывает следующее, если показан Агент.",
        "inputSchema": {"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]},
    },
    {
        "name": "get_weather",
        "description": "Возвращает текущую погоду и прогноз для настроенного города.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force_refresh": {"type": "boolean", "description": "Принудительно обновить данные с Open-Meteo."}
            },
        },
    },
    {
        "name": "set_weather_city",
        "description": "Меняет город и единицы температуры для виджета погоды.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "Название города (на русском или английском)."},
                "units": {"type": "string", "enum": ["C", "F"]},
            },
            "required": ["city"],
        },
    },
    {
        "name": "get_device_status",
        "description": "Возвращает статус ESP32 (онлайн, IP, RSSI, свободная RAM), активный экран, фильтр задач и последние логи.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_screen_snapshot",
        "description": "Возвращает текущий кадр 7.5\" E-Ink экрана (800x480 PNG) в виде изображения + метаданные.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_2fa_services",
        "description": "Возвращает ТОЛЬКО названия и логины подключённых 2FA сервисов (без секретов и кодов).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "flash_2fa_on_screen",
        "description": "Безопасно показывает 2FA коды на физическом E-Ink экране на ограниченное время (без передачи кодов в LLM).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "duration_sec": {"type": "integer", "description": "Сколько секунд держать экран 2FA открытым (5–300, по умолчанию 30)."}
            },
        },
    },
    {
        "name": "get_2fa_code",
        "description": "Возвращает текущий 2FA код ТОЛЬКО если пользователь явно включил 'Разрешить MCP читать коды 2FA' в настройках.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Название сервиса или логин."}},
            "required": ["query"],
        },
    },
    {
        "name": "start_focus",
        "description": "Запускает режим Фокус / Помодоро («Кот следит за тобой») на 7.5\" E-Ink экране.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "ID задачи для фокуса (опционально)."},
                "task_text": {"type": "string", "description": "Название задачи (если task_id не указан)."},
                "work_min": {"type": "integer", "description": "Длительность работы в минутах (1–120, по умолчанию 25)."},
                "break_min": {"type": "integer", "description": "Длительность перерыва в минутах (1–60, по умолчанию 5)."},
            },
        },
    },
    {
        "name": "stop_focus",
        "description": "Останавливает активный таймер Фокус / Помодоро и возвращает предыдущий экран.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

RESOURCES_SPEC: list[dict[str, Any]] = [
    {
        "uri": "trmnl://tasks/my-day",
        "name": "Задачи на сегодня",
        "description": "Список задач «Мой день» и важных задач в JSON.",
        "mimeType": "application/json",
    },
    {
        "uri": "trmnl://weather/current",
        "name": "Текущая погода",
        "description": "Актуальные данные Open-Meteo и прогноз на ближайшие часы и 4 дня.",
        "mimeType": "application/json",
    },
    {
        "uri": "trmnl://device/status",
        "name": "Статус дисплея и ESP32",
        "description": "Активный экран, фильтр задач, телеметрия платы и адрес сервера.",
        "mimeType": "application/json",
    },
]

PROMPTS_SPEC: list[dict[str, Any]] = [
    {
        "name": "morning_briefing",
        "description": "Собрать погоду и задачи дня и красиво вывести утренний брифинг на 5-й экран [5] АГЕНТ.",
        "arguments": [],
    },
    {
        "name": "triage_tasks",
        "description": "Проанализировать все активные задачи, выделить приоритеты и разбить крупные задачи на шаги.",
        "arguments": [],
    },
]


def _text_result(data: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def execute_tool(service: Any, name: str, args: dict[str, Any] | None = None, *, log_source: str = "MCP") -> dict[str, Any]:
    """Выполняет MCP-инструмент напрямую поверх TRMNLService."""
    a = args or {}
    try:
        result = _dispatch_tool(service, name, a)
        summary = f"ok" if not result.get("isError") else "error"
        service.log(log_source, "TOOL", name, 200 if not result.get("isError") else 400, summary)
        return result
    except Exception as exc:  # noqa: BLE001
        service.log(log_source, "TOOL", name, 500, str(exc)[:100])
        return _text_result({"ok": False, "error": str(exc)}, is_error=True)


def _dispatch_tool(service: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "list_tasks":
        flt = str(args.get("filter") or "all")
        list_id = args.get("list_id")
        query = str(args.get("query") or "").strip().lower()
        tasks = service.todos.list_todos()
        if list_id:
            tasks = [t for t in tasks if t.get("list_id") == list_id]
        if flt == "my_day":
            tasks = [t for t in tasks if t.get("my_day")]
        elif flt == "important":
            tasks = [t for t in tasks if t.get("important")]
        elif flt == "planned":
            tasks = [t for t in tasks if t.get("due_date")]
        elif flt == "pending":
            tasks = [t for t in tasks if not t.get("done")]
        elif flt == "done":
            tasks = [t for t in tasks if t.get("done")]
        if query:
            tasks = [
                t for t in tasks
                if query in f"{t.get('text','')} {t.get('note','')} {' '.join(s.get('text','') for s in t.get('steps') or [])}".lower()
            ]
        return _text_result({"ok": True, "count": len(tasks), "tasks": tasks})

    if name == "create_task":
        item = service.todos.add_todo(
            str(args.get("text") or ""),
            list_id=str(args.get("list_id") or "tasks"),
            important=bool(args.get("important", False)),
            my_day=bool(args.get("my_day", True)),
            due_date=args.get("due_date"),
            note=str(args.get("note") or ""),
            steps=args.get("steps") or [],
        )
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "task": item})

    if name == "update_task":
        tid = str(args.get("id") or "")
        if not tid:
            return _text_result("Не передан id задачи", is_error=True)
        updated = service.todos.update_todo(
            tid,
            text=args.get("text"),
            note=args.get("note"),
            done=args.get("done"),
            important=args.get("important"),
            my_day=args.get("my_day"),
            due_date=args.get("due_date") if args.get("due_date") is not None else None,
            clear_due_date="due_date" in args and args.get("due_date") is None,
            list_id=args.get("list_id"),
            steps=args.get("steps"),
        )
        if not updated:
            return _text_result(f"Задача {tid} не найдена", is_error=True)
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "task": updated})

    if name == "delete_task":
        tid = str(args.get("id") or "")
        ok = service.todos.delete_todo(tid)
        if not ok:
            return _text_result(f"Задача {tid} не найдена", is_error=True)
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "deleted_id": tid})

    if name == "add_task_step":
        tid = str(args.get("task_id") or "")
        step_text = str(args.get("text") or "").strip()
        if not step_text:
            return _text_result("Пустой текст шага", is_error=True)
        tasks = service.todos.list_todos()
        target = next((t for t in tasks if t["id"] == tid), None)
        if not target:
            return _text_result(f"Задача {tid} не найдена", is_error=True)
        steps = list(target.get("steps") or [])
        steps.append({"text": step_text, "done": bool(args.get("done", False))})
        updated = service.todos.update_todo(tid, steps=steps)
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "task": updated})

    if name == "list_todo_lists":
        lists = service.storage.list_todo_lists()
        return _text_result({"ok": True, "lists": lists})

    if name == "create_todo_list":
        lst = service.storage.add_todo_list(str(args.get("title") or ""), color=str(args.get("color") or "#2564cf"))
        service.sse.publish("state_updated", {"list_created": lst["id"]})
        return _text_result({"ok": True, "list": lst})

    if name == "switch_screen":
        mode = str(args.get("mode") or "").strip().lower()
        force_full = bool(args.get("force_full", False))
        frame = service.switch_mode(mode, force_full=force_full, source="mcp:switch_screen")
        return _text_result({"ok": True, "active_mode": frame.mode, "frame_hash": frame.frame_hash, "refresh_mode": frame.refresh_mode})

    if name == "set_todo_display_filter":
        flt = service.storage.set_todo_display_filter(str(args.get("filter") or ""))
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "display_filter": flt})

    if name == "push_agent_screen":
        screen = service.storage.set_agent_screen(args)
        switch_now = bool(args.get("switch_now", True))
        if switch_now:
            frame = service.switch_mode("agent", force_full=False, source="mcp:push_agent_screen")
        else:
            frame = service.rebuild_frame(refresh_mode="partial", notify=True, push=service.storage.get_active_mode() == "agent")
        return _text_result(
            {
                "ok": True,
                "active_mode": frame.mode,
                "frame_hash": frame.frame_hash,
                "screen": service.storage.get_agent_message(screen["id"]),
            }
        )

    if name == "list_agent_messages":
        offset = max(0, int(args.get("offset", 0)))
        limit = max(1, min(100, int(args.get("limit", 20))))
        return _text_result({"ok": True, **service.storage.get_agent_messages(offset, limit)})

    if name == "acknowledge_agent_message":
        try:
            message = service.storage.act_on_agent_message(str(args.get("message_id") or ""), "acknowledge")
        except KeyError:
            raise ValueError("Сообщение не найдено")
        service.rebuild_frame(refresh_mode="partial", notify=True, push=service.storage.get_active_mode() == "agent")
        return _text_result({"ok": True, "message": message})

    if name == "get_weather":
        force = bool(args.get("force_refresh", False))
        w = service._get_weather_snapshot(force=force)
        return _text_result({"ok": True, "weather": w})

    if name == "set_weather_city":
        city = str(args.get("city") or "").strip()
        cfg = service.storage.get_weather_config()
        units = str(args.get("units") or cfg.get("units", "C"))
        geo = geocode_city(city)
        new_cfg = service.storage.set_weather_config(geo["city"], geo["lat"], geo["lon"], units=units)
        w = service._get_weather_snapshot(force=True)
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "config": new_cfg, "weather": w})

    if name == "get_device_status":
        frame = service.current_frame()
        return _text_result(
            {
                "ok": True,
                "active_mode": service.storage.get_active_mode(),
                "modes": [{"key": m, "label": MODE_LABELS[m]} for m in MODES],
                "todo_display_filter": service.storage.get_todo_display_filter(),
                "frame_hash": frame.frame_hash,
                "rendered_at": frame.rendered_at,
                "server_lan_url": f"http://{service.lan_ip}:{service.port}",
                "stats": service.storage.get_stats_summary(),
                "focus": service.storage.get_focus(),
                "device": service.storage.get_device_status(),
                "recent_logs": service.storage.list_logs()[:10],
            }
        )

    if name == "get_screen_snapshot":
        frame = service.current_frame()
        b64 = base64.b64encode(frame.png_bytes).decode("ascii")
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "mode": frame.mode,
                            "frame_hash": frame.frame_hash,
                            "rendered_at": frame.rendered_at,
                            "size": "800x480",
                            "raw_bytes": len(frame.raw_bin_bytes),
                        },
                        ensure_ascii=False,
                    ),
                },
                {
                    "type": "image",
                    "data": b64,
                    "mimeType": "image/png",
                },
            ],
            "isError": False,
        }

    if name == "list_2fa_services":
        safe = [
            {
                "id": a["id"],
                "issuer": a.get("issuer", ""),
                "label": a.get("label", ""),
                "digits": a.get("digits", 6),
                "is_demo": bool(a.get("is_demo", False)),
            }
            for a in service.storage.list_totp_accounts()
        ]
        return _text_result({"ok": True, "count": len(safe), "services": safe, "note": "Секреты и коды скрыты из соображений безопасности."})

    if name == "flash_2fa_on_screen":
        dur = max(5, min(300, int(args.get("duration_sec") or 30)))
        service.storage.set_totp_auto_hide_sec(dur)
        frame = service.switch_mode("2fa", force_full=True, source="mcp:flash_2fa")
        return _text_result({"ok": True, "active_mode": frame.mode, "auto_hide_sec": dur, "frame_hash": frame.frame_hash})

    if name == "get_2fa_code":
        mcp_cfg = service.storage.get_mcp_settings()
        if not mcp_cfg.get("allow_2fa_codes"):
            return _text_result(
                {
                    "ok": False,
                    "error": "Чтение 2FA кодов через MCP запрещено настройками безопасности. "
                    "Используйте flash_2fa_on_screen или включите 'Разрешить MCP читать коды 2FA' во вкладке «MCP».",
                },
                is_error=True,
            )
        query = str(args.get("query") or "").strip().lower()
        matches = []
        for acc in service.storage.list_totp_accounts():
            hay = f"{acc.get('issuer','')} {acc.get('label','')}".lower()
            if query in hay:
                code, rem = generate_totp(
                    acc["secret"],
                    period=int(acc.get("period", 30)),
                    digits=int(acc.get("digits", 6)),
                    algorithm=str(acc.get("algorithm", "SHA1")),
                )
                matches.append(
                    {
                        "issuer": acc.get("issuer", ""),
                        "label": acc.get("label", ""),
                        "code": format_code(code),
                        "remaining_sec": rem,
                    }
                )
        if not matches:
            return _text_result({"ok": False, "error": f"2FA сервис «{query}» не найден"}, is_error=True)
        return _text_result({"ok": True, "matches": matches})

    if name == "start_focus":
        focus = service.storage.start_focus(
            task_id=args.get("task_id"),
            task_text=str(args.get("task_text") or ""),
            work_min=int(args.get("work_min") or 25),
            break_min=int(args.get("break_min") or 5),
        )
        service._last_focus_bucket = -1
        service._last_focus_push_bucket = -1
        frame = service.switch_mode("focus", force_full=True, source="mcp:start_focus")
        return _text_result({"ok": True, "active_mode": frame.mode, "frame_hash": frame.frame_hash, "focus": focus})

    if name == "stop_focus":
        focus = service.storage.stop_focus()
        service._last_focus_bucket = -1
        service._last_focus_push_bucket = -1
        if service.storage.get_active_mode() == "focus":
            prev = service.storage.get_previous_mode()
            frame = service.switch_mode(prev, force_full=True, source="mcp:stop_focus")
        else:
            frame = service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        return _text_result({"ok": True, "active_mode": frame.mode, "frame_hash": frame.frame_hash, "focus": focus})

    return _text_result(f"Неизвестный инструмент MCP: {name}", is_error=True)


def _read_resource(service: Any, uri: str) -> dict[str, Any]:
    if uri == "trmnl://tasks/my-day":
        tasks = [t for t in service.todos.list_todos() if t.get("my_day") or t.get("important")]
        text = json.dumps({"tasks": tasks}, ensure_ascii=False, indent=2)
    elif uri == "trmnl://weather/current":
        text = json.dumps(service._get_weather_snapshot(force=False), ensure_ascii=False, indent=2)
    elif uri == "trmnl://device/status":
        text = json.dumps(
            {
                "active_mode": service.storage.get_active_mode(),
                "todo_display_filter": service.storage.get_todo_display_filter(),
                "server_lan_url": f"http://{service.lan_ip}:{service.port}",
                "stats": service.storage.get_stats_summary(),
                "focus": service.storage.get_focus(),
                "device": service.storage.get_device_status(),
            },
            ensure_ascii=False,
            indent=2,
        )
    else:
        raise KeyError(f"Ресурс не найден: {uri}")
    return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}


def handle_mcp_request(service: Any, message: dict[str, Any]) -> dict[str, Any] | None:
    """Обрабатывает одиночное JSON-RPC 2.0 сообщение MCP. Возвращает None для notifications."""
    req_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    is_notification = "id" not in message

    if method == "notifications/initialized" or (is_notification and str(method).startswith("notifications/")):
        return None

    try:
        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or PROTOCOL_VERSION)
            proto = client_proto if client_proto in ("2025-03-26", "2024-11-05") else PROTOCOL_VERSION
            result = {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS_SPEC}
        elif method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            result = execute_tool(service, tool_name, tool_args, log_source="MCP")
        elif method == "resources/list":
            result = {"resources": RESOURCES_SPEC}
        elif method == "resources/read":
            uri = str(params.get("uri") or "")
            result = _read_resource(service, uri)
        elif method == "prompts/list":
            result = {"prompts": PROMPTS_SPEC}
        elif method == "prompts/get":
            pname = str(params.get("name") or "")
            if pname == "morning_briefing":
                result = {
                    "description": "Утренний брифинг на 5-й экран TRMNL",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": (
                                    "Прочитай ресурсы trmnl://weather/current и trmnl://tasks/my-day, "
                                    "составь короткий утренний брифинг на русском и выведи его на 7.5\" экран "
                                    "через инструмент push_agent_screen (блоки metrics + checklist/list)."
                                ),
                            },
                        }
                    ],
                }
            elif pname == "triage_tasks":
                result = {
                    "description": "Разбор задач и приоритизация",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": (
                                    "Вызови list_tasks(filter='pending'), выдели 3 главные задачи, "
                                    "при необходимости обнови важность через update_task и добавь шаги через add_task_step."
                                ),
                            },
                        }
                    ],
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Промпт не найден: {pname}"},
                }
        else:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Метод не поддерживается: {method}"},
            }

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    except KeyError as exc:
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": str(exc)}}
    except Exception as exc:  # noqa: BLE001
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32603, "message": str(exc)}}


def build_mcp_info(server_lan_url: str, base_dir: str) -> dict[str, Any]:
    """Возвращает метаданные MCP и готовые сниппеты конфигурации для ИИ-клиентов."""
    http_url = f"{server_lan_url.rstrip('/')}/mcp"
    stdio_script = f"{base_dir}\\mcp_stdio.py"
    return {
        "server_name": SERVER_NAME,
        "version": SERVER_VERSION,
        "protocol_version": PROTOCOL_VERSION,
        "http_url": http_url,
        "local_http_url": "http://127.0.0.1:8090/mcp",
        "counts": {
            "tools": len(TOOLS_SPEC),
            "resources": len(RESOURCES_SPEC),
            "prompts": len(PROMPTS_SPEC),
        },
        "tools": [{"name": t["name"], "description": t["description"]} for t in TOOLS_SPEC],
        "resources": RESOURCES_SPEC,
        "prompts": PROMPTS_SPEC,
        "http_config": {
            "mcpServers": {
                "trmnl": {
                    "url": "http://127.0.0.1:8090/mcp",
                    "headers": {"Authorization": "Bearer <КЛЮЧ_ПРОФИЛЯ>"},
                }
            }
        },
        "stdio_config": {
            "mcpServers": {
                "trmnl": {
                    "command": "python",
                    "args": [stdio_script],
                    "env": {"TRMNL_URL": "http://127.0.0.1:8090", "TRMNL_PROFILE_TOKEN": "<КЛЮЧ_ПРОФИЛЯ>"},
                }
            }
        },
    }
