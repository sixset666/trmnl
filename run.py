"""Точка входа локального сервера TRMNL 7.5" E-Ink."""

from __future__ import annotations

import argparse
import sys

from server.app import create_app
from server.config import DEFAULT_HOST, DEFAULT_PORT, DISCOVERY_UDP_PORT
from server.discovery import DiscoveryResponder
from server.hotkeys import HotkeyListener


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TRMNL 7.5\" E-Ink локальный сервер и эмулятор")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Адрес привязки (по умолчанию 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Порт HTTP (по умолчанию 8090)")
    parser.add_argument("--no-hotkeys", action="store_true", help="Отключить глобальные хоткеи Windows")
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    args = parse_args()
    app, service = create_app(port=args.port, start_bg=True)
    discovery = DiscoveryResponder(http_port=args.port, udp_port=DISCOVERY_UDP_PORT)
    discovery_ok = discovery.start()

    hotkey_listener: HotkeyListener | None = None
    if not args.no_hotkeys:
        def _on_hotkey(action: str, label: str) -> None:
            force = action == "refresh"
            service.switch_mode(action, force_full=force, source=f"hotkey:{label}")

        hotkey_listener = HotkeyListener(_on_hotkey)
        hotkey_listener.start()

    print("=" * 60)
    print("  TRMNL 7.5\" E-Ink Server запущен")
    print(f"  Веб-эмулятор на этом ПК:   http://localhost:{args.port}")
    print(f"  Адрес для прошивки ESP32:  http://{service.lan_ip}:{args.port}")
    print("  API кадра для ESP32:       GET /api/device/frame.bin (48 000 байт)")
    print("  Heartbeat от ESP32:        POST /api/device/heartbeat")
    print(f"  UDP автопоиск клиентов:    порт {DISCOVERY_UDP_PORT} ({'активен' if discovery_ok else 'ошибка'})")
    print("=" * 60)

    try:
        app.run(host=args.host, port=args.port, threaded=True, use_reloader=False)
    except KeyboardInterrupt:
        print("\nОстановка сервера...")
    finally:
        discovery.stop()
        if hotkey_listener:
            hotkey_listener.stop()
        service.stop_background_loop()


if __name__ == "__main__":
    main()
