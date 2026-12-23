"""UDP-автообнаружение сервера «Делюги • TRMNL» в локальной сети.

Клиенты (Windows и Android) шлют broadcast `DELUGI_DISCOVER` на порт 41890,
и сервер отвечает JSON с рабочим HTTP-портом — адрес подхватывается сам.
"""

from __future__ import annotations

import json
import socket
import threading

from .config import APP_VERSION, DISCOVERY_UDP_PORT

DISCOVER_PREFIXES = (b"DELUGI_DISCOVER", b"TRMNL_DISCOVER")


class DiscoveryResponder:
    """Фоновый UDP-ответчик для автоматического поиска сервера клиентами."""

    def __init__(self, http_port: int, udp_port: int = DISCOVERY_UDP_PORT, version: str = APP_VERSION) -> None:
        self.http_port = int(http_port)
        self.udp_port = int(udp_port)
        self.version = version
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None

    def start(self) -> bool:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self.udp_port))
            sock.settimeout(0.6)
            self._sock = sock
        except OSError as exc:
            print(f"[DISCOVERY] Не удалось открыть UDP :{self.udp_port}: {exc}")
            return False

        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="udp-discovery", daemon=True)
        self._thread.start()
        return True

    def _loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        reply = json.dumps(
            {
                "service": "trmnl",
                "name": "Делюги • TRMNL",
                "port": self.http_port,
                "version": self.version,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if any(data.startswith(p) for p in DISCOVER_PREFIXES):
                try:
                    sock.sendto(reply, addr)
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
