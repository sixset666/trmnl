"""Flask HTTP-сервер TRMNL 7.5" E-Ink: API для ESP32, веб-эмулятор, SSE и фоновый цикл."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import json
import queue
import threading
import time
from typing import Any

from flask import Flask, Response, g, jsonify, redirect, render_template, request, send_file, stream_with_context
from werkzeug.local import LocalProxy
import requests

from .config import (
    APP_VERSION,
    BASE_DIR,
    CLOCK_REFRESH_MINUTES,
    COLOR_PLANES,
    DEFAULT_PORT,
    DATA_DIR,
    DEVICE_POLL_INTERVAL_MS,
    DEVICE_PUSH_TIMEOUT_SECONDS,
    FRAME_BYTES,
    HOTKEY_LIST,
    MODE_LABELS,
    MODES,
    PLANE_BYTES,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
    detect_lan_ip,
)
from .mcp_server import PROTOCOL_VERSION as MCP_PROTOCOL_VERSION, build_mcp_info, handle_mcp_request
from .renderer import RenderedFrame, render_frame, totp_display_codes
from .storage import LocalTodoProvider, Storage
from .totp import format_code, generate_totp, parse_import_input, parse_otpauth_uri
from .updates import DEFAULT_GITHUB_REPO, download_release_asset, get_latest_release
from .weather import WeatherService, geocode_city
from .display_settings import register_display_settings
from .profiles import ServiceRegistry


class SSEBroker:
    """Простой потокобезопасный брокер Server-Sent Events для веб-эмулятора."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[queue.Queue[tuple[str, dict[str, Any]]]] = []

    def subscribe(self) -> queue.Queue[tuple[str, dict[str, Any]]]:
        q: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue(maxsize=64)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[tuple[str, dict[str, Any]]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def publish(self, event: str, payload: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait((event, payload))
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait((event, payload))
                except queue.Empty:
                    pass


class TRMNLService:
    """Координирует состояние, погоду, рендеринг, SSE и push на ESP32."""

    def __init__(self, port: int = DEFAULT_PORT, storage: Storage | None = None) -> None:
        self.port = port
        self.device_token = ""
        self.storage = storage or Storage()
        self.todos = LocalTodoProvider(self.storage)
        self.weather = WeatherService()
        self.sse = SSEBroker()
        self._render_lock = threading.RLock()
        self._current_frame: RenderedFrame | None = None
        self._last_minute_key: str = ""
        self._last_totp_codes: tuple[str, ...] | None = None
        self._last_focus_push_bucket: int = -1
        self._bg_stop = threading.Event()
        self._bg_thread: threading.Thread | None = None

        self.lan_ip = detect_lan_ip()
        # Первый рендер при старте (partial -> быстрый Ч/Б на 3-color гибридном режиме)
        self.rebuild_frame(force_full=False, notify=False, push=False)

    def _get_weather_snapshot(self, *, force: bool = False) -> dict[str, Any]:
        cfg = self.storage.get_weather_config()
        return self.weather.get_weather(
            city=cfg.get("city", "Москва"),
            lat=cfg.get("lat", 55.7558),
            lon=cfg.get("lon", 37.6173),
            force=force,
        )

    def current_frame(self) -> RenderedFrame:
        with self._render_lock:
            if self._current_frame is None:
                return self.rebuild_frame(force_full=False, notify=False, push=False)
            return self._current_frame

    def rebuild_frame(
        self,
        *,
        force_full: bool = False,
        refresh_mode: str | None = None,
        notify: bool = True,
        push: bool = True,
        weather_force: bool = False,
    ) -> RenderedFrame:
        with self._render_lock:
            state = self.storage.snapshot()
            w_data = self._get_weather_snapshot(force=weather_force)
            if refresh_mode is None:
                refresh_mode = "full" if (force_full or state.get("force_full_refresh")) else "partial"
            now_ts = time.time()
            frame = render_frame(state, w_data, now=now_ts, refresh_mode=refresh_mode)
            self._last_totp_codes = totp_display_codes(state, now_ts) if frame.mode == "2fa" else None
            pixels_changed = self._current_frame is None or self._current_frame.frame_hash != frame.frame_hash
            self._current_frame = frame
            if state.get("force_full_refresh"):
                self.storage.clear_force_full()

        if notify:
            self.sse.publish(
                "frame_updated",
                {
                    "frame_hash": frame.frame_hash,
                    "mode": frame.mode,
                    "refresh_mode": frame.refresh_mode,
                    "rendered_at": frame.rendered_at,
                    "frame_bytes": len(frame.raw_bin_bytes),
                },
            )
            self.sse.publish("state_updated", {"active_mode": frame.mode, "frame_hash": frame.frame_hash})

        if push and (pixels_changed or frame.refresh_mode == "full"):
            self.push_refresh_to_esp32(frame)

        return frame

    def log(self, direction: str, method: str, path: str, status: int | str = 200, detail: str = "") -> dict[str, Any]:
        entry = self.storage.add_log(direction, method, path, status=status, detail=detail)
        self.sse.publish("log_added", entry)
        return entry

    def push_refresh_to_esp32(self, frame: RenderedFrame) -> None:
        dev = self.storage.get_device_status()
        if not dev.get("online") or dev.get("is_simulator"):
            return
        ip = dev.get("ip")
        push_port = dev.get("push_port")
        if not ip or not push_port:
            return

        url = f"http://{ip}:{push_port}/refresh"
        payload = {
            "hash": frame.frame_hash,
            "mode": frame.mode,
            "refresh_mode": frame.refresh_mode,
            "frame_url": f"http://{self.lan_ip}:{self.port}/api/device/frame.bin",
        }

        def _worker() -> None:
            try:
                headers = {"Authorization": f"Bearer {self.device_token}"} if self.device_token else {}
                resp = requests.post(url, json=payload, headers=headers, timeout=DEVICE_PUSH_TIMEOUT_SECONDS)
                self.log("SERVER -> ESP32", "POST", f"{ip}:{push_port}/refresh", resp.status_code, f"mode={frame.mode} ({frame.refresh_mode})")
            except Exception as exc:  # noqa: BLE001
                self.log("SERVER -> ESP32", "POST", f"{ip}:{push_port}/refresh", "ERR", str(exc)[:100])

        threading.Thread(target=_worker, name="esp32-push", daemon=True).start()

    def switch_mode(self, mode: str, *, force_full: bool = False, source: str = "web") -> RenderedFrame:
        old_mode = self.storage.get_active_mode()
        if mode == "focus" and source.startswith("hotkey"):
            focus = self.storage.get_focus()
            if not focus.get("active"):
                self.storage.start_focus()
        self.storage.set_mode(mode, force_full=force_full)
        new_mode = self.storage.get_active_mode()
        actual_full = bool(force_full or mode == "refresh")
        frame = self.rebuild_frame(
            force_full=actual_full,
            refresh_mode="full" if actual_full else "partial",
            notify=True,
            push=True,
        )
        direction = "HOTKEY" if source.startswith("hotkey") else ("ESP32 -> SERVER" if source.startswith("esp32") else "WEB")
        self.log(direction, "POST", "/api/mode", 200, f"{old_mode} → {new_mode} ({frame.refresh_mode}) [{source}]")
        return frame

    def build_public_state(self) -> dict[str, Any]:
        snap = self.storage.snapshot()
        frame = self.current_frame()
        now_ts = time.time()
        w_data = self._get_weather_snapshot(force=False)

        # Список 2FA без утечки секрета в обычный state
        public_2fa = []
        for acc in snap.get("totp_accounts") or []:
            period = int(acc.get("period", 30))
            digits = int(acc.get("digits", 6))
            algo = str(acc.get("algorithm", "SHA1"))
            try:
                code, rem = generate_totp(acc["secret"], period=period, digits=digits, algorithm=algo, now=now_ts)
                code_fmt = format_code(code)
            except Exception:  # noqa: BLE001
                code, rem, code_fmt = "", 0, "ERR OR"
            public_2fa.append(
                {
                    "id": acc["id"],
                    "issuer": acc.get("issuer", ""),
                    "label": acc.get("label", ""),
                    "period": period,
                    "digits": digits,
                    "algorithm": algo,
                    "is_demo": bool(acc.get("is_demo", False)),
                    "code": code_fmt,
                    "remaining": rem,
                }
            )

        auto_hide = int(snap.get("totp_auto_hide_sec", 60))
        auto_hide_left = None
        if snap["active_mode"] == "2fa" and auto_hide > 0:
            auto_hide_left = max(0, int(round(auto_hide - (now_ts - float(snap.get("mode_changed_at", now_ts))))))

        return {
            "active_mode": snap["active_mode"],
            "mode_label": MODE_LABELS.get(snap["active_mode"], snap["active_mode"]),
            "modes": [{"key": m, "label": MODE_LABELS[m]} for m in MODES],
            "frame_hash": frame.frame_hash,
            "refresh_mode": frame.refresh_mode,
            "rendered_at": frame.rendered_at,
            "frame_bytes": FRAME_BYTES,
            "plane_bytes": PLANE_BYTES,
            "color_planes": COLOR_PLANES,
            "screen": {"width": SCREEN_WIDTH, "height": SCREEN_HEIGHT},
            "todos": [t for t in (snap.get("todos") or []) if not t.get("deleted")],
            "todo_lists": [x for x in (snap.get("todo_lists") or []) if not x.get("deleted")],
            "todo_display_filter": snap.get("todo_display_filter", "my_day_important"),
            "weather_config": snap.get("weather") or {},
            "weather": w_data,
            "totp_accounts": public_2fa,
            "totp_auto_hide_sec": auto_hide,
            "totp_auto_hide_left": auto_hide_left,
            "device": snap.get("device") or {},
            "agent_screen": snap.get("agent_screen") or {},
            "agent_revision": snap.get("agent_revision", 0),
            "stats": snap.get("stats_summary") or self.storage.get_stats_summary(),
            "focus": self.storage.get_focus(),
            "mcp_settings": self.storage.get_mcp_settings(),
            "mcp_url": f"http://{self.lan_ip}:{self.port}/mcp",
            "server_lan_ip": self.lan_ip,
            "server_lan_url": f"http://{self.lan_ip}:{self.port}",
            "hotkeys": HOTKEY_LIST,
            "logs": self.storage.list_logs()[:40],
        }

    def start_background_loop(self) -> None:
        if self._bg_thread and self._bg_thread.is_alive():
            return
        self._bg_stop.clear()
        self._bg_thread = threading.Thread(target=self._background_tick, name="trmnl-bg", daemon=True)
        self._bg_thread.start()

    def stop_background_loop(self) -> None:
        self._bg_stop.set()
        if self._bg_thread and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=2.0)

    def _background_tick(self) -> None:
        while not self._bg_stop.wait(1.0):
            try:
                now_ts = time.time()
                mode = self.storage.get_active_mode()
                dt_now = datetime.fromtimestamp(now_ts)
                # Каждая минута только при включённом частичном обновлении на живой плате.
                device = self.storage.get_device_status()
                clock_minutes = 1 if device.get("online") and device.get("partial_updates_enabled") else CLOCK_REFRESH_MINUTES
                clock_bucket = f"{clock_minutes}:{dt_now.strftime('%Y-%m-%d %H')}:{dt_now.minute // clock_minutes}"

                agent_expired = self.storage.advance_agent_messages(now_ts)
                if agent_expired:
                    if mode == "agent":
                        if not self.storage.get_agent_screen().get("id"):
                            self.storage.set_mode(self.storage.get_previous_mode(), keep_previous=False)
                        self.rebuild_frame(refresh_mode="partial", notify=True, push=True)
                        continue
                    self.sse.publish("state_updated", {"agent_updated": True})

                focus_transition = self.storage.advance_focus_if_needed(now_ts)
                if focus_transition == "to_break":
                    self._last_focus_push_bucket = -1
                    if mode == "focus":
                        frame = self.rebuild_frame(force_full=False, notify=True, push=True)
                        self.log("SERVER", "FOCUS", "/api/focus", 200, f"Перерыв 5 мин ({frame.frame_hash})")
                    else:
                        self.sse.publish("state_updated", {"focus_phase": "break"})
                    continue
                if focus_transition == "finished":
                    self._last_focus_push_bucket = -1
                    if mode == "focus":
                        prev = self.storage.get_previous_mode()
                        self.storage.set_mode(prev, force_full=False, keep_previous=False)
                        frame = self.rebuild_frame(force_full=False, notify=True, push=True)
                        self.log("SERVER", "FOCUS", "/api/focus", 200, f"Фокус-сессия завершена → {prev} ({frame.frame_hash})")
                    else:
                        self.sse.publish("state_updated", {"focus_finished": True})
                    continue

                if mode == "2fa":
                    auto_hide = self.storage.get_totp_auto_hide_sec()
                    elapsed = now_ts - self.storage.get_mode_changed_at()
                    if auto_hide > 0 and elapsed >= auto_hide:
                        prev = self.storage.get_previous_mode()
                        self.storage.set_mode(prev, force_full=False, keep_previous=False)
                        frame = self.rebuild_frame(force_full=False, notify=True, push=True)
                        self.log("SERVER", "TIMER", "/api/mode", 200, f"Автоскрытие 2FA → {prev} ({frame.frame_hash})")
                        continue

                    # Учитываем period каждого видимого аккаунта (30/60/... сек).
                    # Один код не меняет кадр из-за часов, таймера или границы 30 с.
                    codes = totp_display_codes(self.storage.snapshot(), now_ts)
                    if codes != self._last_totp_codes:
                        self.rebuild_frame(refresh_mode="partial", notify=True, push=True)
                elif mode == "agent":
                    if clock_bucket != self._last_minute_key:
                        self._last_minute_key = clock_bucket
                        self.rebuild_frame(refresh_mode="partial", notify=True, push=True)
                elif mode == "focus":
                    focus = self.storage.get_focus()
                    if focus.get("active"):
                        rem = int(focus.get("remaining_sec") or 0)
                        # Частичный цикл панели ~2,7 с; интервал берём из настроек платы.
                        # Для полного режима сохраняем минутный интервал.
                        focus_interval = device.get("focus_refresh_interval_sec", 5) if device.get("online") and device.get("partial_updates_enabled") else 60
                        focus_bucket = rem // focus_interval
                        if focus_bucket != self._last_focus_push_bucket:
                            self._last_focus_push_bucket = focus_bucket
                            self.rebuild_frame(refresh_mode="partial", notify=True, push=True)
                    elif clock_bucket != self._last_minute_key:
                        self._last_minute_key = clock_bucket
                        self.rebuild_frame(refresh_mode="partial", notify=True, push=True)
                else:
                    if clock_bucket != self._last_minute_key:
                        self._last_minute_key = clock_bucket
                        self.rebuild_frame(refresh_mode="partial", notify=True, push=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[BG] Ошибка фонового цикла: {exc}")


def create_app(port: int = DEFAULT_PORT, storage: Storage | None = None, start_bg: bool = True,
               data_dir: Path | None = None) -> tuple[Flask, ServiceRegistry]:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
    registry = ServiceRegistry(port, data_dir or (storage.state_file.parent if storage else DATA_DIR), start_bg)
    app.config["TRMNL_SERVICE"] = registry
    service = LocalProxy(lambda: g.trmnl_service)
    register_display_settings(app, service)
    profile_attempts = {}
    attempts_lock = threading.Lock()
    device_paths = {"/api/device/heartbeat", "/api/device/frame.bin", "/api/device/event"}

    @app.before_request
    def authenticate_request():
        # Cookie-запросы браузера не принимаем с чужого Origin. Нативные клиенты используют Bearer.
        origin = request.headers.get("Origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            return jsonify(ok=False, error="Недопустимый источник запроса"), 403
        if request.path.startswith("/static/") or request.path in {"/login", "/api/profiles/create", "/api/profiles/select", "/api/ping"}:
            return None
        header = request.headers.get("Authorization", "")
        token = header[7:] if header.startswith("Bearer ") else request.cookies.get("delugi_session", "")
        user = registry.accounts.authenticate(token)
        is_device = False
        if user is None and request.path in device_paths:
            user = registry.accounts.authenticate(token, device=True)
            is_device = user is not None
        if user is None:
            if request.path == "/":
                return redirect("/login")
            return jsonify(ok=False, error="Выберите свой профиль", code="authentication_required"), 401
        g.user, g.auth_token, g.is_device = user, token, is_device
        expected = request.headers.get("X-Profile-ID") or request.args.get("profile_id")
        if expected and expected != user["id"]:
            return jsonify(ok=False, error="Профиль изменён в другой вкладке. Выберите его снова.", code="profile_changed"), 409
        g.trmnl_service = registry.for_user(user)

    @app.after_request
    def private_response(response):
        if not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if getattr(g, "user", None):
            response.headers["X-Profile-ID"] = g.user["id"]
        return response

    @app.get("/login")
    def login_page():
        return render_template("login.html")

    @app.post("/api/profiles/create")
    @app.post("/api/profiles/select")
    def select_profile_api():
        now = time.monotonic()
        with attempts_lock:
            for key in list(profile_attempts):
                if now - profile_attempts[key][0] > 900:
                    del profile_attempts[key]
            key = request.remote_addr
            first, count = profile_attempts.get(key, (now, 0))
            if count >= 60:
                return jsonify(ok=False, error="Слишком много запросов. Повторите через 15 минут."), 429
            profile_attempts[key] = (first, count + 1)
        body = request.get_json(silent=True) or {}
        if request.path.endswith("create"):
            name = body.get("name")
            if not isinstance(name, str):
                return jsonify(ok=False, error="Укажите название профиля"), 400
            try:
                user, token = registry.accounts.create(name)
            except ValueError as exc:
                return jsonify(ok=False, error=str(exc)), 400
        else:
            token = body.get("token")
            user = registry.accounts.authenticate(token) if isinstance(token, str) else None
            if user is None:
                return jsonify(ok=False, error="Неизвестный ключ профиля"), 401
        response = jsonify(ok=True, user=registry.accounts.public(user), token=token)
        response.set_cookie("delugi_session", token, httponly=True, secure=request.is_secure,
                            samesite="Strict", max_age=365 * 86400)
        return response

    @app.post("/api/profiles/leave")
    def leave_profile_api():
        response = jsonify(ok=True)
        response.delete_cookie("delugi_session")
        return response

    @app.get("/api/profiles/current")
    def account_api():
        return jsonify(ok=True, user=registry.accounts.public(g.user))

    @app.get("/api/account/device")
    def device_account_api():
        return jsonify(ok=True, device_token=g.user["device_token"], user=registry.accounts.public(g.user))

    # ---------- Веб-интерфейс ----------
    @app.route("/")
    def index() -> str:
        return render_template("index.html", server_lan_url=f"http://{service.lan_ip}:{service.port}", profile_name=g.user["name"], profile_id=g.user["id"])

    @app.route("/api/state")
    def api_state() -> Response:
        return jsonify(service.build_public_state())

    @app.route("/api/events")
    def api_events() -> Response:
        sub = service.sse.subscribe()

        def _gen():
            try:
                frame = service.current_frame()
                yield f"event: connected\ndata: {json.dumps({'frame_hash': frame.frame_hash, 'mode': frame.mode})}\n\n"
                while True:
                    try:
                        event, payload = sub.get(timeout=15.0)
                        yield f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    except queue.Empty:
                        yield ": keepalive\n\n"
            finally:
                service.sse.unsubscribe(sub)

        return Response(
            stream_with_context(_gen()),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ---------- Переключение режимов ----------
    @app.route("/api/mode", methods=["POST"])
    def api_mode() -> Response:
        body = request.get_json(silent=True) or {}
        mode = str(body.get("mode") or "").strip().lower()
        force_full = bool(body.get("force_full", False))
        source = str(body.get("source") or "web")
        try:
            frame = service.switch_mode(mode, force_full=force_full, source=source)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify(
            {
                "ok": True,
                "active_mode": frame.mode,
                "frame_hash": frame.frame_hash,
                "refresh_mode": frame.refresh_mode,
                "rendered_at": frame.rendered_at,
            }
        )

    # ---------- Sync API (Desktop / Android клиенты) ----------
    @app.route("/api/ping", methods=["GET"])
    def api_ping() -> Response:
        return jsonify(
            {
                "ok": True,
                "service": "trmnl",
                "version": APP_VERSION,
                "server_time_ms": int(time.time() * 1000),
                "authentication_required": True,
            }
        )

    @app.route("/api/sync", methods=["POST"])
    def api_sync() -> Response:
        body = request.get_json(silent=True) or {}
        client_todos = body.get("todos") if isinstance(body.get("todos"), list) else []
        client_lists = body.get("lists") if isinstance(body.get("lists"), list) else []
        client_name = str(body.get("client_id") or "client")[:32]

        result = service.storage.merge_sync(client_todos=client_todos, client_lists=client_lists)
        if result["changed"]:
            service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
            service.sse.publish("state_updated", {"sync": True})

        if client_todos or client_lists or result["changed"]:
            service.log(
                "SYNC",
                "POST",
                "/api/sync",
                200,
                f"{client_name}: +{len(result['accepted_todo_ids'])} задач, +{len(result['accepted_list_ids'])} списков",
            )

        return jsonify(
            {
                "ok": True,
                "server_time_ms": result["server_time_ms"],
                "accepted_todo_ids": result["accepted_todo_ids"],
                "profile_id": g.user["id"],
                "accepted_list_ids": result["accepted_list_ids"],
                "todos": result["todos"],
                "lists": result["lists"],
                "stats": result["stats"],
                "focus": result["focus"],
            }
        )

    # ---------- Статистика, ранги и Фокус/Помодоро API ----------
    @app.route("/api/stats", methods=["GET"])
    def api_stats() -> Response:
        return jsonify({"ok": True, "stats": service.storage.get_stats_summary()})

    @app.route("/api/focus", methods=["GET"])
    def api_focus_get() -> Response:
        return jsonify({"ok": True, "focus": service.storage.get_focus(), "active_mode": service.storage.get_active_mode()})

    @app.route("/api/focus/start", methods=["POST"])
    def api_focus_start() -> Response:
        body = request.get_json(silent=True) or {}
        try:
            focus = service.storage.start_focus(
                task_id=body.get("task_id"),
                task_text=str(body.get("task_text") or ""),
                work_min=int(body.get("work_min") or 25),
                break_min=int(body.get("break_min") or 5),
            )
        except (TypeError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        service._last_focus_push_bucket = -1
        switch_now = bool(body.get("switch_now", True))
        if switch_now:
            frame = service.switch_mode("focus", force_full=False, source="web:focus")
        else:
            frame = service.rebuild_frame(refresh_mode="partial", notify=True, push=service.storage.get_active_mode() == "focus")
        service.log("WEB", "POST", "/api/focus/start", 200, f"{focus['task_text'][:36]} ({focus['work_sec'] // 60} мин)")
        return jsonify({"ok": True, "focus": focus, "active_mode": frame.mode, "frame_hash": frame.frame_hash})

    @app.route("/api/focus/stop", methods=["POST"])
    def api_focus_stop() -> Response:
        focus = service.storage.stop_focus()
        service._last_focus_push_bucket = -1
        if service.storage.get_active_mode() == "focus":
            prev = service.storage.get_previous_mode()
            frame = service.switch_mode(prev, force_full=False, source="web:focus_stop")
        else:
            frame = service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "POST", "/api/focus/stop", 200, f"Остановлено → {frame.mode}")
        return jsonify({"ok": True, "focus": focus, "active_mode": frame.mode, "frame_hash": frame.frame_hash})

    # ---------- To-Do API ----------
    @app.route("/api/todos/display-filter", methods=["GET", "POST"])
    def api_todos_display_filter() -> Response:
        if request.method == "GET":
            return jsonify({"ok": True, "filter": service.storage.get_todo_display_filter()})
        body = request.get_json(silent=True) or {}
        try:
            new_filter = service.storage.set_todo_display_filter(str(body.get("filter") or ""))
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "POST", "/api/todos/display-filter", 200, f"filter={new_filter}")
        return jsonify({"ok": True, "filter": new_filter})

    @app.route("/api/todos", methods=["GET"])
    def api_todos_list() -> Response:
        return jsonify(
            {
                "ok": True,
                "todos": service.todos.list_todos(),
                "lists": service.storage.list_todo_lists(),
                "display_filter": service.storage.get_todo_display_filter(),
            }
        )

    @app.route("/api/todos", methods=["POST"])
    def api_todos_add() -> Response:
        body = request.get_json(silent=True) or {}
        try:
            item = service.todos.add_todo(
                str(body.get("text") or ""),
                priority=str(body.get("priority") or "normal"),
                list_id=str(body.get("list_id") or "tasks"),
                note=str(body.get("note") or ""),
                important=body.get("important"),
                my_day=bool(body.get("my_day", True)),
                due_date=body.get("due_date"),
                steps=body.get("steps"),
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "POST", "/api/todos", 201, f"Добавлена: {item['text'][:40]}")
        return jsonify({"ok": True, "todo": item}), 201

    @app.route("/api/todos/<todo_id>", methods=["PATCH"])
    def api_todos_update(todo_id: str) -> Response:
        body = request.get_json(silent=True) or {}
        try:
            updated = service.todos.update_todo(
                todo_id,
                text=body.get("text"),
                note=body.get("note"),
                done=body.get("done"),
                priority=body.get("priority"),
                important=body.get("important"),
                my_day=body.get("my_day"),
                due_date=body.get("due_date"),
                clear_due_date="due_date" in body and body.get("due_date") is None,
                list_id=body.get("list_id"),
                steps=body.get("steps"),
            )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        if not updated:
            return jsonify({"ok": False, "error": "Задача не найдена"}), 404
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "PATCH", f"/api/todos/{todo_id}", 200, f"done={updated['done']}")
        return jsonify({"ok": True, "todo": updated})

    @app.route("/api/todos/<todo_id>", methods=["DELETE"])
    def api_todos_delete(todo_id: str) -> Response:
        if not service.todos.delete_todo(todo_id):
            return jsonify({"ok": False, "error": "Задача не найдена"}), 404
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "DELETE", f"/api/todos/{todo_id}", 200, "Удалена")
        return jsonify({"ok": True})

    # ---------- Погода API ----------
    @app.route("/api/weather/config", methods=["GET"])
    def api_weather_get() -> Response:
        cfg = service.storage.get_weather_config()
        data = service._get_weather_snapshot(force=False)
        return jsonify({"ok": True, "config": cfg, "weather": data})

    @app.route("/api/weather/config", methods=["POST"])
    def api_weather_set() -> Response:
        body = request.get_json(silent=True) or {}
        force = bool(body.get("force_refresh", False))
        cfg = service.storage.get_weather_config()
        units = str(body.get("units") or cfg.get("units", "C"))
        city_input = body.get("city")

        if city_input and str(city_input).strip() != cfg.get("city"):
            try:
                geo = geocode_city(str(city_input))
                cfg = service.storage.set_weather_config(geo["city"], geo["lat"], geo["lon"], units=units)
                force = True
            except Exception as exc:  # noqa: BLE001
                return jsonify({"ok": False, "error": str(exc)}), 400
        elif units != cfg.get("units"):
            cfg = service.storage.set_weather_config(cfg["city"], cfg["lat"], cfg["lon"], units=units)

        w_data = service._get_weather_snapshot(force=force)
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True, weather_force=False)
        service.log("WEB", "POST", "/api/weather/config", 200, f"Город: {cfg['city']} ({units})")
        return jsonify({"ok": True, "config": cfg, "weather": w_data})

    # ---------- 2FA (TOTP) API ----------
    @app.route("/api/2fa", methods=["GET"])
    def api_2fa_list() -> Response:
        state = service.build_public_state()
        return jsonify(
            {
                "ok": True,
                "accounts": state["totp_accounts"],
                "auto_hide_sec": state["totp_auto_hide_sec"],
            }
        )

    @app.route("/api/2fa", methods=["POST"])
    def api_2fa_add() -> Response:
        body = request.get_json(silent=True) or {}
        uri = str(body.get("otpauth_uri") or "").strip()
        try:
            if uri:
                parsed = parse_otpauth_uri(uri)
                acc = service.storage.add_totp_account(**parsed)
            else:
                acc = service.storage.add_totp_account(
                    issuer=str(body.get("issuer") or "Сервис"),
                    label=str(body.get("label") or ""),
                    secret=str(body.get("secret") or ""),
                    period=int(body.get("period") or 30),
                    digits=int(body.get("digits") or 6),
                    algorithm=str(body.get("algorithm") or "SHA1"),
                )
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "POST", "/api/2fa", 201, f"Добавлен аккаунт: {acc['issuer']}")
        return jsonify({"ok": True, "account": {k: v for k, v in acc.items() if k != "secret"}}), 201

    @app.route("/api/2fa/import/preview", methods=["POST"])
    def api_2fa_import_preview() -> Response:
        body = request.get_json(silent=True) or {}
        raw = str(body.get("uri") or body.get("uris") or "").strip()
        try:
            parsed = parse_import_input(raw)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

        existing_secrets = {
            (a.get("secret") or "").upper() for a in service.storage.list_totp_accounts()
        }
        items = []
        for idx, acc in enumerate(parsed):
            is_dup = acc.get("secret", "").upper() in existing_secrets
            items.append(
                {
                    **acc,
                    "index": idx,
                    "already_exists": is_dup,
                }
            )
        return jsonify({"ok": True, "items": items})

    @app.route("/api/2fa/import/commit", methods=["POST"])
    def api_2fa_import_commit() -> Response:
        body = request.get_json(silent=True) or {}
        accounts = body.get("accounts")
        if not isinstance(accounts, list) or not accounts:
            return jsonify({"ok": False, "error": "Не выбрано ни одного аккаунта для импорта"}), 400
        skip_dup = bool(body.get("skip_duplicates", True))
        remove_demo = bool(body.get("remove_demo", False))
        result = service.storage.import_totp_accounts(
            accounts,
            skip_duplicates=skip_dup,
            remove_demo=remove_demo,
        )
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log(
            "WEB",
            "POST",
            "/api/2fa/import/commit",
            200,
            f"Импортировано: {result['added']}, пропущено: {result['skipped']}, удалено демо: {result['removed_demo']}",
        )
        return jsonify({"ok": True, **result})

    # ---------- MCP Streamable HTTP Endpoint ----------
    @app.route("/mcp", methods=["POST", "GET", "DELETE"])
    def mcp_endpoint() -> Response:
        if request.method == "GET":
            return jsonify(
                {
                    "ok": True,
                    "service": "trmnl-eink",
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "hint": "Используйте POST JSON-RPC 2.0 для MCP-запросов.",
                }
            ), 200
        if request.method == "DELETE":
            return Response(status=204)

        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
            ), 400

        if isinstance(payload, list):
            responses = []
            for msg in payload:
                if isinstance(msg, dict):
                    res = handle_mcp_request(service, msg)
                    if res is not None:
                        responses.append(res)
            if not responses:
                return Response(status=202)
            return Response(
                json.dumps(responses, ensure_ascii=False),
                mimetype="application/json",
                headers={"MCP-Protocol-Version": MCP_PROTOCOL_VERSION},
            )

        if not isinstance(payload, dict):
            return jsonify(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
            ), 400

        res = handle_mcp_request(service, payload)
        if res is None:
            return Response(status=202)
        return Response(
            json.dumps(res, ensure_ascii=False),
            mimetype="application/json",
            headers={"MCP-Protocol-Version": MCP_PROTOCOL_VERSION},
        )

    @app.route("/api/mcp/info", methods=["GET"])
    def api_mcp_info() -> Response:
        return jsonify({"ok": True, **build_mcp_info(f"http://{service.lan_ip}:{service.port}", str(BASE_DIR))})

    @app.route("/api/mcp/settings", methods=["GET", "POST"])
    def api_mcp_settings() -> Response:
        if request.method == "GET":
            return jsonify({"ok": True, "settings": service.storage.get_mcp_settings()})
        body = request.get_json(silent=True) or {}
        settings = service.storage.set_mcp_settings(body)
        service.log("WEB", "POST", "/api/mcp/settings", 200, f"allow_2fa_codes={settings['allow_2fa_codes']}")
        return jsonify({"ok": True, "settings": settings})

    # ---------- Экран [5] Агент ----------
    @app.route("/api/agent/screen", methods=["POST"])
    def api_agent_screen() -> Response:
        body = request.get_json(silent=True) or {}
        try:
            screen = service.storage.set_agent_screen(body)
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        switch_now = bool(body.get("switch_now", True))
        if switch_now:
            frame = service.switch_mode("agent", force_full=False, source="web:agent_screen")
        else:
            frame = service.rebuild_frame(refresh_mode="partial", notify=True, push=service.storage.get_active_mode() == "agent")
        return jsonify({"ok": True, "screen": service.storage.get_agent_message(screen["id"]),
                        "active_mode": frame.mode, "frame_hash": frame.frame_hash})

    @app.get("/api/agent/messages")
    def api_agent_messages():
        try:
            offset = max(0, int(request.args.get("offset", 0)))
            limit = max(1, min(100, int(request.args.get("limit", 20))))
        except ValueError:
            return jsonify(ok=False, error="Некорректная страница истории"), 400
        return jsonify(ok=True, **service.storage.get_agent_messages(offset, limit))

    @app.post("/api/agent/messages/<message_id>/<action>")
    def api_agent_message_action(message_id, action):
        try:
            message = service.storage.act_on_agent_message(message_id, action)
        except KeyError:
            return jsonify(ok=False, error="Сообщение не найдено"), 404
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        if action == "show":
            frame = service.switch_mode("agent", source="web:agent_message")
        else:
            frame = service.rebuild_frame(refresh_mode="partial", notify=True,
                                          push=service.storage.get_active_mode() == "agent")
        return jsonify(ok=True, message=message, active_mode=frame.mode)

    @app.route("/api/2fa/<account_id>", methods=["DELETE"])
    def api_2fa_delete(account_id: str) -> Response:
        if not service.storage.delete_totp_account(account_id):
            return jsonify({"ok": False, "error": "Аккаунт не найден"}), 404
        service.rebuild_frame(refresh_mode="partial", notify=True, push=True)
        service.log("WEB", "DELETE", f"/api/2fa/{account_id}", 200, "Удалён")
        return jsonify({"ok": True})

    @app.route("/api/2fa/settings", methods=["POST"])
    def api_2fa_settings() -> Response:
        body = request.get_json(silent=True) or {}
        try:
            sec = service.storage.set_totp_auto_hide_sec(int(body.get("auto_hide_sec", 60)))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Некорректное значение секунд"}), 400
        service.rebuild_frame(refresh_mode="partial", notify=True, push=False)
        service.log("WEB", "POST", "/api/2fa/settings", 200, f"auto_hide_sec={sec}")
        return jsonify({"ok": True, "auto_hide_sec": sec})

    # ---------- Device HTTP API (двусторонний обмен с ESP32) ----------
    @app.route("/api/device/heartbeat", methods=["POST"])
    def api_device_heartbeat() -> Response:
        body = request.get_json(silent=True) or {}
        remote_ip = request.remote_addr or ""
        # Адрес для push берём из соединения, а не из подставленного поля пакета.
        if g.is_device:
            body["ip"] = remote_ip
        dev = service.storage.update_device(body, remote_ip=remote_ip)
        frame = service.current_frame()
        last_hash = str(body.get("last_hash") or "")
        needs_update = last_hash != frame.frame_hash

        detail = (
            f"ip={dev.get('ip')} rssi={dev.get('rssi')} "
            f"update={'YES' if needs_update else 'NO'} hash={frame.frame_hash}"
        )
        service.log("ESP32 -> SERVER", "POST", "/api/device/heartbeat", 200, detail)
        service.sse.publish("state_updated", {"device": dev, "frame_hash": frame.frame_hash})

        return jsonify(
            {
                "ok": True,
                "needs_update": needs_update,
                "profile_id": g.user["id"],
                "frame_hash": frame.frame_hash,
                "mode": frame.mode,
                "refresh_mode": frame.refresh_mode,
                "frame_bytes": len(frame.raw_bin_bytes),
                "plane_bytes": PLANE_BYTES,
                "color_planes": COLOR_PLANES,
                "screen_width": SCREEN_WIDTH,
                "screen_height": SCREEN_HEIGHT,
                "frame_url": "/api/device/frame.bin",
                "poll_interval_ms": DEVICE_POLL_INTERVAL_MS,
                "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        )

    @app.route("/api/device/frame.bin", methods=["GET"])
    def api_device_frame_bin() -> Response:
        frame = service.current_frame()
        client = request.args.get("client", "esp32")
        service.log(
            "ESP32 -> SERVER",
            "GET",
            "/api/device/frame.bin",
            200,
            f"{len(frame.raw_bin_bytes)} B hash={frame.frame_hash} ({frame.mode}/{frame.refresh_mode}) [{client}]",
        )
        return Response(
            frame.raw_bin_bytes,
            mimetype="application/octet-stream",
            headers={
                "Content-Length": str(len(frame.raw_bin_bytes)),
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "X-Frame-Hash": frame.frame_hash,
                "X-Refresh-Mode": frame.refresh_mode,
                "X-Active-Mode": frame.mode,
                "X-Rendered-At": frame.rendered_at,
                "X-Screen-Width": str(SCREEN_WIDTH),
                "X-Screen-Height": str(SCREEN_HEIGHT),
                "X-Color-Planes": str(COLOR_PLANES),
            },
        )

    @app.route("/api/device/frame.png", methods=["GET"])
    def api_device_frame_png() -> Response:
        frame = service.current_frame()
        return Response(
            frame.png_bytes,
            mimetype="image/png",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "X-Frame-Hash": frame.frame_hash,
                "X-Refresh-Mode": frame.refresh_mode,
                "X-Active-Mode": frame.mode,
                "X-Rendered-At": frame.rendered_at,
            },
        )

    @app.route("/api/device/event", methods=["POST"])
    def api_device_event() -> Response:
        body = request.get_json(silent=True) or {}
        event_type = str(body.get("event") or "unknown")
        value = body.get("value")
        service.log("ESP32 -> SERVER", "POST", "/api/device/event", 200, f"{event_type}: {value}")
        if event_type == "button_press":
            target = str(value or "next")
            try:
                frame = service.switch_mode(target, source="esp32:button")
                return jsonify({"ok": True, "mode": frame.mode, "frame_hash": frame.frame_hash})
            except ValueError:
                pass
        return jsonify({"ok": True, "received": event_type})

    # ---------- Прокси обновлений GitHub Releases ----------
    @app.route("/api/updates/latest", methods=["GET"])
    def api_updates_latest() -> Response:
        repo = request.args.get("repo") or DEFAULT_GITHUB_REPO
        force = request.args.get("force") in ("1", "true", "yes")
        try:
            rel = get_latest_release(repo, force=force)
            return jsonify(rel)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.route("/api/updates/asset/<int:asset_id>/<path:filename>", methods=["GET"])
    def api_updates_asset(asset_id: int, filename: str) -> Response:
        repo = request.args.get("repo") or DEFAULT_GITHUB_REPO
        try:
            path = download_release_asset(repo, asset_id, filename)
            service.log("UPDATE", "GET", f"/api/updates/asset/{asset_id}", 200, f"{filename} ({path.stat().st_size} B)")
            return send_file(path, as_attachment=True, download_name=filename, mimetype="application/octet-stream")
        except Exception as exc:  # noqa: BLE001
            service.log("UPDATE", "GET", f"/api/updates/asset/{asset_id}", 502, str(exc)[:100])
            return jsonify({"ok": False, "error": str(exc)}), 502

    @app.route("/api/logs", methods=["GET"])
    def api_logs() -> Response:
        return jsonify({"ok": True, "logs": service.storage.list_logs()})

    @app.route("/api/simulator/heartbeat", methods=["POST"])
    def api_simulator_heartbeat() -> Response:
        """Симулирует обмен ESP32: POST heartbeat -> GET frame.bin (116 160 байт)."""
        frame = service.current_frame()
        sim_payload = {
            "mac": "AA:BB:CC:11:22:33",
            "ip": "127.0.0.1 (симулятор)",
            "rssi": -54,
            "free_heap": 184320,
            "uptime_sec": 342,
            "last_hash": "0000000000000000",
            "firmware": "1.0.0-sim",
            "simulator": True,
        }
        dev = service.storage.update_device(sim_payload, remote_ip="127.0.0.1")
        service.log(
            "ESP32 -> SERVER",
            "POST",
            "/api/device/heartbeat",
            200,
            f"SIM rssi=-54 update=YES hash={frame.frame_hash}",
        )
        service.log(
            "ESP32 -> SERVER",
            "GET",
            "/api/device/frame.bin",
            200,
            f"SIM скачал {len(frame.raw_bin_bytes)} байт ({frame.mode}/{frame.refresh_mode})",
        )
        service.sse.publish("state_updated", {"device": dev, "frame_hash": frame.frame_hash})
        return jsonify(
            {
                "ok": True,
                "device": dev,
                "frame_hash": frame.frame_hash,
                "frame_bytes": len(frame.raw_bin_bytes),
                "mode": frame.mode,
                "refresh_mode": frame.refresh_mode,
                "rendered_at": frame.rendered_at,
            }
        )

    return app, registry
