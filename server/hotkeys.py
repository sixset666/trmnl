"""Глобальные горячие клавиши Windows (RegisterHotKey через ctypes)."""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable

import requests

# Константы Win32 API
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

# Виртуальные коды клавиш
VK_1 = 0x31
VK_2 = 0x32
VK_3 = 0x33
VK_4 = 0x34
VK_5 = 0x35
VK_6 = 0x36
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_R = 0x52

HOTKEY_BINDINGS: list[tuple[int, int, int, str, str]] = [
    (1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_1, "todo", "Ctrl+Alt+1"),
    (2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_2, "weather", "Ctrl+Alt+2"),
    (3, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_3, "2fa", "Ctrl+Alt+3"),
    (4, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_4, "dashboard", "Ctrl+Alt+4"),
    (8, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_5, "agent", "Ctrl+Alt+5"),
    (9, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_6, "focus", "Ctrl+Alt+6"),
    (5, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_RIGHT, "next", "Ctrl+Alt+→"),
    (6, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_LEFT, "prev", "Ctrl+Alt+←"),
    (7, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_R, "refresh", "Ctrl+Alt+R"),
]


class HotkeyListener:
    """Фоновый слушатель глобальных хоткеев Windows."""

    def __init__(self, on_action: Callable[[str, str], None]) -> None:
        self._on_action = on_action
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self.registered: list[str] = []
        self.failed: list[str] = []
        self._running = False

    def start(self) -> bool:
        if sys.platform != "win32":
            print("[HOTKEYS] Глобальные хоткеи поддерживаются только на Windows.")
            return False
        if self._running:
            return True
        self._ready.clear()
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="win-hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return bool(self.registered)

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        if sys.platform == "win32" and self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _run_loop(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        id_to_binding: dict[int, tuple[str, str]] = {}
        self.registered = []
        self.failed = []

        for hk_id, modifiers, vk, action, label in HOTKEY_BINDINGS:
            if user32.RegisterHotKey(None, hk_id, modifiers, vk):
                id_to_binding[hk_id] = (action, label)
                self.registered.append(label)
            else:
                self.failed.append(label)
                print(f"[HOTKEYS] Не удалось зарегистрировать {label} (занято другой программой?)")

        if self.registered:
            print(f"[HOTKEYS] Активны: {', '.join(self.registered)}")

        self._ready.set()

        msg = wintypes.MSG()
        try:
            while self._running:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    binding = id_to_binding.get(int(msg.wParam))
                    if binding:
                        action, label = binding
                        try:
                            self._on_action(action, label)
                        except Exception as exc:  # noqa: BLE001
                            print(f"[HOTKEYS] Ошибка обработки {label}: {exc}")
        finally:
            for hk_id in list(id_to_binding.keys()):
                user32.UnregisterHotKey(None, hk_id)
            self._thread_id = None


def _http_callback(base_url: str) -> Callable[[str, str], None]:
    def _send(action: str, label: str) -> None:
        payload = {"mode": action, "force_full": action == "refresh", "source": f"hotkey:{label}"}
        requests.post(f"{base_url}/api/mode", json=payload, timeout=2.0)

    return _send


def main() -> None:
    """Автономный запуск слушателя хоткеев: python -m server.hotkeys."""
    base_url = "http://127.0.0.1:8090"
    if len(sys.argv) > 1:
        base_url = sys.argv[1].rstrip("/")
    listener = HotkeyListener(_http_callback(base_url))
    listener.start()
    print(f"[HOTKEYS] Отправка команд на {base_url}. Нажмите Ctrl+C для выхода.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        listener.stop()


if __name__ == "__main__":
    main()
