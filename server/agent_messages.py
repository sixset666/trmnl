"""Сохраняемая очередь агента. Вызывается только под блокировкой Storage."""
from copy import deepcopy
from datetime import datetime
import time
import uuid

PRIORITIES = {"normal": 0, "high": 1, "urgent": 2}


def empty_screen():
    return {"title": "АГЕНТ", "subtitle": "Сообщений пока нет", "source": "АГЕНТ",
            "blocks": [{"type": "text", "text": "Здесь появятся результаты работы агентов. Очередь и история доступны в панели «Агент»."}],
            "footer_note": "", "expires_at": None, "queue_count": 0}


def normalize_message(payload, now=None):
    if not isinstance(payload, dict):
        raise ValueError("Сообщение должно быть объектом")
    now = time.time() if now is None else now
    priority = payload.get("priority", "normal")
    if not isinstance(priority, str) or priority not in PRIORITIES:
        raise ValueError("Приоритет: normal, high или urgent")
    ttl = payload.get("ttl_sec")
    if ttl is None:
        ttl = 0
    if type(ttl) is not int or not 0 <= ttl <= 86400:
        raise ValueError("Время показа: целое число от 0 до 86400 секунд")
    title = str(payload.get("title") or "АГЕНТ").strip()[:48] or "АГЕНТ"
    subtitle = str(payload.get("subtitle") or "").strip()[:96]
    source = str(payload.get("source") or "АГЕНТ").strip()[:16] or "АГЕНТ"
    footer_note = str(payload.get("footer_note") or "").strip()[:100]

    raw_blocks = payload.get("blocks")
    blocks: list[dict[str, Any]] = []
    if isinstance(raw_blocks, list):
        for blk in raw_blocks[:6]:
            if not isinstance(blk, dict):
                continue
            blk = dict(blk)
            for key in ("items", "headers", "rows"):
                if not isinstance(blk.get(key), list):
                    blk[key] = []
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

    return {"id": "agent-" + uuid.uuid4().hex[:16], "title": title, "subtitle": subtitle,
            "source": source, "blocks": blocks, "footer_note": footer_note,
            "priority": priority, "ttl_sec": ttl, "created_at": now,
            "updated_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "status": "queued", "shown_at": None, "expires_at": None,
            "archived_at": None, "archive_reason": None}


class AgentInbox:
    def __init__(self, state):
        self.state = state
        self.messages = state["agent_messages"]

    def active(self):
        return next((m for m in self.messages if m["status"] == "active"), None)

    def queued(self):
        # Стабильная сортировка сохраняет FIFO даже при совпадении времени отправки.
        return sorted((m for m in self.messages if m["status"] == "queued"),
                      key=lambda m: (-PRIORITIES[m["priority"]], m["created_at"]))

    def project(self):
        screen = deepcopy(self.active() or empty_screen())
        screen["queue_count"] = len(self.queued())
        self.state["agent_screen"] = screen

    def changed(self):
        self.project()
        self.state["agent_revision"] = int(self.state.get("agent_revision", 0)) + 1

    def activate(self, now):
        if self.active() is None:
            pending = self.queued()
            if pending:
                message = pending[0]
                message.update(status="active", shown_at=now,
                               expires_at=now + message["ttl_sec"] if message["ttl_sec"] else None)

    def expire(self, now, activate_next=True):
        message = self.active()
        if message and message.get("expires_at") and now >= message["expires_at"]:
            message.update(status="archived", archived_at=now, archive_reason="expired", expires_at=None)
            if activate_next:
                self.activate(now)
            self.changed()
            return True
        return False

    def enter(self, now):
        # Просроченная карточка уходит в историю до входа, не выталкивая пользователя обратно.
        self.expire(now, activate_next=False)
        self.activate(now)
        self.changed()

    def enqueue(self, payload, now):
        message = normalize_message(payload, now)
        self.messages.append(message)
        if self.state.get("active_mode") == "agent":
            self.expire(now, activate_next=False)
            self.activate(now)
        self.changed()
        return deepcopy(message)

    def find(self, message_id):
        message = next((m for m in self.messages if m["id"] == message_id), None)
        if message is None:
            raise KeyError("Сообщение не найдено")
        return message

    def acknowledge(self, message_id, now):
        message = self.find(message_id)
        if message["status"] != "archived":
            message.update(status="archived", archived_at=now, archive_reason="read", expires_at=None)
            if self.state.get("active_mode") == "agent":
                self.activate(now)
            self.changed()
        return deepcopy(message)

    def show(self, message_id, now):
        message = self.find(message_id)
        if message["status"] == "archived":
            # Повтор сохраняет прежнюю запись истории и создаёт новую доставку.
            message = normalize_message(message, now)
            self.messages.append(message)
        current = self.active()
        if current and current["id"] != message["id"]:
            current.update(status="queued", expires_at=None)
        message.update(status="active", shown_at=now,
                       expires_at=now + message["ttl_sec"] if message["ttl_sec"] else None)
        self.changed()
        return deepcopy(message)

    def view(self, offset=0, limit=20):
        history = sorted((m for m in self.messages if m["status"] == "archived"),
                         key=lambda m: m["archived_at"], reverse=True)
        return deepcopy({"active": self.active(), "queued": self.queued(),
                         "history": history[offset:offset + limit], "history_total": len(history),
                         "history_offset": offset, "revision": self.state.get("agent_revision", 0)})


def migrate_messages(state):
    if isinstance(state.get("agent_messages"), list):
        AgentInbox(state).project()
        return False
    state["agent_messages"] = []
    legacy = state.get("agent_screen") or {}
    factory = legacy.get("subtitle") == "Управление из вашей IDE через /mcp"
    if legacy.get("blocks") and not factory:
        now = time.time()
        message = normalize_message(legacy, now)
        try:
            message["created_at"] = datetime.fromisoformat(legacy["updated_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            pass
        expiry = legacy.get("expires_at")
        if expiry and expiry <= now:
            message.update(status="archived", archived_at=expiry, archive_reason="expired")
        elif state.get("active_mode") == "agent":
            message.update(status="active", shown_at=now, expires_at=expiry)
            message["ttl_sec"] = max(1, int(expiry - now)) if expiry else 0
        elif expiry:
            message["ttl_sec"] = max(1, int(expiry - now))
        state["agent_messages"].append(message)
    AgentInbox(state).changed()
    return True
