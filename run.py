"""Точка входа локального сервера TRMNL 7.5" E-Ink."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sys
from typing import Any

from server.app import create_app
from server.config import (
    APP_VERSION,
    COLOR_PLANES,
    DATA_DIR,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DISCOVERY_UDP_PORT,
    FRAME_BYTES,
    SCREEN_HEIGHT,
    SCREEN_WIDTH,
)
from server.discovery import DiscoveryResponder
from server.hotkeys import HotkeyListener

MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 МБ
ERROR_ALREADY_EXISTS = 183
_SINGLE_INSTANCE_HANDLE: Any = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TRMNL 7.5\" E-Ink локальный сервер и эмулятор")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Адрес привязки (по умолчанию 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Порт HTTP (по умолчанию 8090)")
    parser.add_argument("--no-hotkeys", action="store_true", help="Отключить глобальные хоткеи Windows")
    parser.add_argument("--log-file", default=None, help="Путь к файлу логов (для тихого запуска через pythonw.exe)")
    return parser.parse_args()


class _LogStream:
    """Обёртка над файлом лога для совместимости с print() и Werkzeug без консоли."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size > MAX_LOG_BYTES:
            old_path = self.path.with_suffix(self.path.suffix + ".old")
            try:
                if old_path.exists():
                    old_path.unlink()
                self.path.rename(old_path)
            except OSError:
                pass
        self._file = self.path.open("a", encoding="utf-8", buffering=1)
        self.encoding = "utf-8"

    def write(self, data: str) -> int:
        try:
            return self._file.write(data)
        except OSError:
            return 0

    def flush(self) -> None:
        try:
            self._file.flush()
        except OSError:
            pass

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        return self._file.fileno()


def _configure_stdio(explicit_log_file: str | None) -> Path | None:
    """Если процесс запущен через pythonw.exe (нет консоли) или указан --log-file — пишем в файл."""
    needs_file = explicit_log_file is not None or sys.stdout is None or sys.stderr is None
    if needs_file:
        log_path = Path(explicit_log_file) if explicit_log_file else (DATA_DIR / "server.log")
        stream = _LogStream(log_path)
        sys.stdout = stream  # type: ignore[assignment]
        sys.stderr = stream  # type: ignore[assignment]
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"\n[{ts}] --- Запуск TRMNL v{APP_VERSION} (headless) ---")
        return log_path

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return None


def _acquire_single_instance_lock(port: int) -> bool:
    """Защищает от двойного запуска сервера на одном порту (Windows named mutex)."""
    global _SINGLE_INSTANCE_HANDLE
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        mutex_name = f"Local\\TRMNL_Delugi_Server_{int(port)}"
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        last_err = kernel32.GetLastError()
        if not handle:
            return True
        if last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _SINGLE_INSTANCE_HANDLE = handle
        return True
    except Exception:  # noqa: BLE001
        return True


def main() -> None:
    args = parse_args()
    _configure_stdio(args.log_file)

    if not _acquire_single_instance_lock(args.port):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts}] Сервер TRMNL на порту {args.port} уже запущен — выходим.")
        return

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
    print(f"  TRMNL 7.5\" E-Ink Server v{APP_VERSION} запущен")
    print(f"  Веб-эмулятор на этом ПК:   http://localhost:{args.port}")
    print(f"  Адрес для прошивки ESP32:  http://{service.lan_ip}:{args.port}")
    print(f"  API кадра для ESP32:       GET /api/device/frame.bin ({FRAME_BYTES:,} байт, {SCREEN_WIDTH}x{SCREEN_HEIGHT}, {COLOR_PLANES} слоя)")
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
