"""Настройки подключённого экрана. Источник настроек — NVS самой платы."""

from ipaddress import ip_address

from flask import jsonify, request
import requests


def validate_settings(body):
    if not isinstance(body, dict) or set(body) != {"enabled", "full_interval_sec", "focus_interval_sec"}:
        raise ValueError("Передайте режим, интервал очистки и частоту таймера")
    if type(body["enabled"]) is not bool:
        raise ValueError("Некорректный режим обновления")
    clean = body["full_interval_sec"]
    if type(clean) is not int or not 60 <= clean <= 3600 or clean % 60:
        raise ValueError("Интервал очистки: от 1 до 60 целых минут")
    focus = body["focus_interval_sec"]
    if type(focus) is not int or focus not in (5, 10, 15, 30, 60):
        raise ValueError("Частота таймера: 5, 10, 15, 30 или 60 секунд")
    return dict(body)


def register_display_settings(app, service):
    @app.route("/api/display/settings", methods=["GET", "POST"])
    def display_settings():
        try:
            body = validate_settings(request.get_json(silent=True)) if request.method == "POST" else None
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400

        device = service.storage.get_device_status()
        try:
            address = ip_address(device.get("ip") or "")
            port = int(device.get("push_port") or 80)
            if not address.is_private or not 1 <= port <= 65535:
                raise ValueError()
        except (ValueError, TypeError):
            return jsonify(ok=False, error="Экран ещё не подключён к этому профилю"), 409
        host = f"[{address}]" if address.version == 6 else str(address)
        url = f"http://{host}:{port}/partial_cfg"
        token = getattr(service, "device_token", "")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            # Проверка возможностей до записи: старая прошивка игнорирует новые поля.
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(url, headers=headers, timeout=(3, 35))
                response.raise_for_status()
                settings = response.json()
                if not isinstance(settings, dict) or "focus_interval_sec" not in settings:
                    return jsonify(ok=False, error="Для настроек нужна прошивка 1.3.11 или новее"), 409
                if body is not None:
                    response = session.post(url, headers=headers, json=body, timeout=(3, 35))
                    response.raise_for_status()
                    settings = response.json()
                    if any(settings.get(key) != value for key, value in body.items()):
                        return jsonify(ok=False, error="Экран не подтвердил новые настройки"), 502
        except (requests.RequestException, ValueError, AttributeError):
            return jsonify(ok=False, error="Экран не ответил. Дождитесь окончания обновления и повторите"), 502
        return jsonify(ok=True, settings=settings)
