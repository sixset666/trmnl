"""Единый AI-шлюз TRMNL (OpenAI-совместимый API / Ollama / LM Studio / Google Gemini).

Включает локальные детерминированные фолбэки для разбора задач и базовых команд,
чтобы кнопки в веб-панели, Windows .exe и Android APK оставались полезными даже без LLM.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import re
from typing import Any

import requests

from .mcp_server import TOOLS_SPEC, execute_tool


def _extract_json_block(text: str) -> Any:
    """Достаёт JSON-объект или массив из ответа LLM (в т.ч. в ```json ... ```)."""
    raw = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, flags=re.IGNORECASE)
    if fence:
        raw = fence.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    for start_ch, end_ch in (("{", "}"), ("[", "]")):
        s = raw.find(start_ch)
        e = raw.rfind(end_ch)
        if s != -1 and e != -1 and e > s:
            try:
                return json.loads(raw[s : e + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("LLM вернула невалидный JSON")


def call_llm(
    ai_config: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    *,
    expect_json: bool = False,
    timeout: int = 25,
) -> str:
    provider = str(ai_config.get("provider") or "openai_compat").strip()
    model = str(ai_config.get("model") or "").strip()
    api_key = str(ai_config.get("api_key") or "").strip()
    base_url = str(ai_config.get("base_url") or "http://127.0.0.1:11434/v1").strip().rstrip("/")

    if not model:
        raise ValueError("Не указана модель LLM во вкладке AI & MCP")

    if provider == "gemini":
        if not api_key:
            raise ValueError("Для провайдера Google Gemini нужен API-ключ")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }
        if expect_json:
            body["generationConfig"]["responseMimeType"] = "application/json"
        resp = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError("Gemini вернула пустой ответ")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(str(p.get("text") or "") for p in parts).strip()

    # OpenAI-compatible (Ollama / LM Studio / OpenAI / OpenRouter / DeepSeek)
    url = f"{base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if expect_json:
        payload["response_format"] = {"type": "json_object"}
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code == 400 and expect_json:
        # Некоторые локальные модели не поддерживают response_format
        payload.pop("response_format", None)
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("LLM вернула пустой ответ")
    return str((choices[0].get("message") or {}).get("content") or "").strip()


def test_ai_connection(ai_config: dict[str, Any]) -> dict[str, Any]:
    """Проверяет доступность настроенного LLM-провайдера."""
    try:
        reply = call_llm(
            ai_config,
            "Ответь ровно одним словом: OK",
            "Проверка связи",
            expect_json=False,
            timeout=10,
        )
        return {"ok": True, "provider": ai_config.get("provider"), "model": ai_config.get("model"), "reply": reply[:80]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _heuristic_parse_tasks(text: str, lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Аккуратный локальный разбор задач без LLM (запятые/переносы/сегодня/завтра/важно)."""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    day_after = (now + timedelta(days=2)).strftime("%Y-%m-%d")

    chunks = re.split(r"[\n;]+|,\s*(?=[а-яёa-z])", text or "", flags=re.IGNORECASE)
    # Дополнительно разбиваем конструкции " ... и <глагол/сущ>" только если строка длинная
    default_list = lists[0]["id"] if lists else "tasks"
    results: list[dict[str, Any]] = []

    for raw in chunks:
        cleaned = re.sub(r"^\s*[-*•\d.)]+\s*", "", raw).strip(" .")
        if len(cleaned) < 2:
            continue
        low = cleaned.lower()
        important = bool(re.search(r"\b(важно|срочно|критично|приоритет)\b|!", low))
        due_date = None
        if re.search(r"\bпослезавтра\b", low):
            due_date = day_after
        elif re.search(r"\bзавтра\b", low):
            due_date = tomorrow
        elif re.search(r"\bсегодня\b", low):
            due_date = today

        # Убираем служебные слова из названия
        title = re.sub(r"\b(послезавтра|завтра|сегодня|важно|срочно|критично)\b", "", cleaned, flags=re.IGNORECASE)
        title = re.sub(r"[!]{1,}", "", title)
        title = re.sub(r"\s{2,}", " ", title).strip(" ,.-")
        if not title:
            title = cleaned
        title = title[0].upper() + title[1:]

        results.append(
            {
                "text": title,
                "important": important,
                "my_day": due_date in (None, today),
                "due_date": due_date,
                "list_id": default_list,
                "note": "",
            }
        )
    return results


def parse_tasks_from_text(text: str, lists: list[dict[str, Any]], ai_config: dict[str, Any]) -> dict[str, Any]:
    """Разбирает свободный текст в список структурированных задач."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Введите текст для разбора задач")

    today = datetime.now().strftime("%Y-%m-%d")
    lists_desc = ", ".join(f"{l['id']}='{l['title']}'" for l in lists)
    system = (
        f"Ты парсер задач. Сегодня {today}. Доступные списки: {lists_desc}. "
        "Разбери текст пользователя в JSON-объект формата: "
        '{"tasks": [{"text": "...", "important": false, "my_day": true, "due_date": "YYYY-MM-DD или null", '
        '"list_id": "tasks", "note": ""}]}. Без пояснений, только JSON.'
    )
    try:
        raw = call_llm(ai_config, system, cleaned, expect_json=True, timeout=20)
        parsed = _extract_json_block(raw)
        items = parsed.get("tasks") if isinstance(parsed, dict) else parsed
        if not isinstance(items, list) or not items:
            raise ValueError("Пустой массив tasks от LLM")
        valid_ids = {l["id"] for l in lists} or {"tasks"}
        tasks = []
        for it in items[:12]:
            if not isinstance(it, dict):
                continue
            t_text = str(it.get("text") or "").strip()
            if not t_text:
                continue
            lid = str(it.get("list_id") or "tasks")
            if lid not in valid_ids:
                lid = "tasks"
            due = it.get("due_date")
            if due and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(due)):
                due = None
            tasks.append(
                {
                    "text": t_text[:140],
                    "important": bool(it.get("important", False)),
                    "my_day": bool(it.get("my_day", True)),
                    "due_date": due,
                    "list_id": lid,
                    "note": str(it.get("note") or "")[:300],
                }
            )
        if tasks:
            return {"ok": True, "tasks": tasks, "used_llm": True, "message": f"Разобрано через {ai_config.get('model')}"}
    except Exception as exc:  # noqa: BLE001
        fallback = _heuristic_parse_tasks(cleaned, lists)
        return {
            "ok": True,
            "tasks": fallback,
            "used_llm": False,
            "message": f"Локальный разбор (LLM недоступна: {str(exc)[:80]})",
        }

    fallback = _heuristic_parse_tasks(cleaned, lists)
    return {"ok": True, "tasks": fallback, "used_llm": False, "message": "Локальный разбор"}


def breakdown_task_steps(task_text: str, note: str, ai_config: dict[str, Any]) -> dict[str, Any]:
    """Разбивает задачу на 3–6 конкретных шагов через LLM."""
    cleaned = (task_text or "").strip()
    if not cleaned:
        raise ValueError("Пустой текст задачи")
    system = (
        "Разбей задачу на 3–6 коротких конкретных выполнимых шагов на русском языке. "
        'Верни строго JSON: {"steps": ["шаг 1", "шаг 2", ...]}. Без пояснений.'
    )
    user = f"Задача: {cleaned}" + (f"\nЗаметка: {note.strip()}" if note and note.strip() else "")
    try:
        raw = call_llm(ai_config, system, user, expect_json=True, timeout=20)
        parsed = _extract_json_block(raw)
        items = parsed.get("steps") if isinstance(parsed, dict) else parsed
        steps = [str(s).strip()[:100] for s in (items or []) if str(s).strip()][:8]
        if not steps:
            raise ValueError("Модель не вернула шаги")
        return {"ok": True, "steps": steps, "used_llm": True}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"LLM не настроена или недоступна ({exc}). Укажите Ollama / Gemini / OpenAI во вкладке «AI & MCP» веб-панели.",
        }


def _local_command_fallback(prompt: str, service: Any) -> dict[str, Any]:
    low = prompt.lower().strip()
    actions: list[dict[str, Any]] = []

    if re.search(r"(погод|weather)", low):
        execute_tool(service, "switch_screen", {"mode": "weather"}, log_source="AI")
        actions.append({"tool": "switch_screen", "args": {"mode": "weather"}})
        return {"ok": True, "reply": "Переключил экран на «Погода».", "actions": actions, "used_llm": False}

    if re.search(r"\b2fa\b|двухфактор|totp|коды", low):
        execute_tool(service, "flash_2fa_on_screen", {"duration_sec": 30}, log_source="AI")
        actions.append({"tool": "flash_2fa_on_screen", "args": {"duration_sec": 30}})
        return {"ok": True, "reply": "Показал 2FA на экране на 30 секунд.", "actions": actions, "used_llm": False}

    if re.search(r"(обзор|dashboard|главн)", low):
        execute_tool(service, "switch_screen", {"mode": "dashboard"}, log_source="AI")
        actions.append({"tool": "switch_screen", "args": {"mode": "dashboard"}})
        return {"ok": True, "reply": "Переключил экран на «Обзор».", "actions": actions, "used_llm": False}

    if re.search(r"(задач|todo|мой день)", low) and not re.search(r"(добав|создай)", low):
        execute_tool(service, "switch_screen", {"mode": "todo"}, log_source="AI")
        actions.append({"tool": "switch_screen", "args": {"mode": "todo"}})
        return {"ok": True, "reply": "Переключил экран на «Задачи».", "actions": actions, "used_llm": False}

    if re.search(r"(агент|agent)", low) and not re.search(r"(вывед|покажи текст)", low):
        execute_tool(service, "switch_screen", {"mode": "agent"}, log_source="AI")
        actions.append({"tool": "switch_screen", "args": {"mode": "agent"}})
        return {"ok": True, "reply": "Переключил экран на «Агент».", "actions": actions, "used_llm": False}

    m_add = re.search(r"(?:добавь|создай)\s+(?:задачу\s+)?(.+)", prompt, flags=re.IGNORECASE)
    if m_add:
        parsed = _heuristic_parse_tasks(m_add.group(1), service.storage.list_todo_lists())
        for t in parsed:
            execute_tool(service, "create_task", t, log_source="AI")
            actions.append({"tool": "create_task", "args": {"text": t["text"]}})
        return {"ok": True, "reply": f"Добавил задач: {len(parsed)}.", "actions": actions, "used_llm": False}

    m_show = re.search(r"(?:выведи|покажи)\s+(?:на\s+экран\s+)?(.+)", prompt, flags=re.IGNORECASE)
    if m_show:
        text = m_show.group(1).strip()
        execute_tool(
            service,
            "push_agent_screen",
            {"title": "СООБЩЕНИЕ", "source": "AI", "blocks": [{"type": "text", "text": text}], "switch_now": True},
            log_source="AI",
        )
        actions.append({"tool": "push_agent_screen", "args": {"title": "СООБЩЕНИЕ"}})
        return {"ok": True, "reply": "Вывел текст на экран [5] АГЕНТ.", "actions": actions, "used_llm": False}

    return {
        "ok": True,
        "reply": (
            "Базовый режим (LLM не подключена). Доступны команды: «погода», «2fa», «обзор», "
            "«задачи», «добавь задачу ...», «выведи на экран ...». "
            "Для сложных запросов настройте Ollama / Gemini / OpenAI во вкладке «AI & MCP»."
        ),
        "actions": [],
        "used_llm": False,
    }


def run_agent_command(prompt: str, service: Any) -> dict[str, Any]:
    """Выполняет команду пользователя через LLM + MCP-инструменты (с локальным фолбэком)."""
    cleaned = (prompt or "").strip()
    if not cleaned:
        raise ValueError("Введите команду")

    ai_config = service.storage.get_ai_config(mask_key=False)
    tools_brief = [
        {"name": t["name"], "description": t["description"], "params": list((t["inputSchema"].get("properties") or {}).keys())}
        for t in TOOLS_SPEC
        if t["name"] not in ("get_screen_snapshot", "get_2fa_code")
    ]
    today = datetime.now().strftime("%Y-%m-%d %H:%M")
    system = (
        f"Ты встроенный ассистент экрана TRMNL 7.5\" E-Ink. Сейчас {today}. "
        f"Доступные инструменты: {json.dumps(tools_brief, ensure_ascii=False)}.\n"
        "На каждом шаге отвечай СТРОГО JSON-объектом:\n"
        '1) Если нужно вызвать инструмент: {"action": "call", "tool": "<name>", "args": {...}}\n'
        '2) Если задача выполнена и можно ответить: {"action": "reply", "text": "<краткий ответ по-русски>"}'
    )

    actions: list[dict[str, Any]] = []
    history = f"Запрос пользователя: {cleaned}"

    try:
        for _ in range(3):
            raw = call_llm(ai_config, system, history, expect_json=True, timeout=22)
            step = _extract_json_block(raw)
            if not isinstance(step, dict):
                break
            if step.get("action") == "call" and step.get("tool"):
                t_name = str(step["tool"])
                t_args = step.get("args") if isinstance(step.get("args"), dict) else {}
                res = execute_tool(service, t_name, t_args, log_source="AI")
                actions.append({"tool": t_name, "args": t_args, "error": bool(res.get("isError"))})
                res_txt = ""
                if res.get("content"):
                    res_txt = str(res["content"][0].get("text") or "")[:900]
                history += f"\nВызван {t_name} -> {res_txt}"
                continue
            reply_text = str(step.get("text") or "Готово.")
            return {"ok": True, "reply": reply_text, "actions": actions, "used_llm": True}
        return {"ok": True, "reply": "Команда выполнена.", "actions": actions, "used_llm": True}
    except Exception:  # noqa: BLE001
        if actions:
            return {"ok": True, "reply": "Часть действий выполнена, но LLM перестала отвечать.", "actions": actions, "used_llm": True}
        return _local_command_fallback(cleaned, service)
