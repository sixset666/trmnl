"""Конфигурация локального сервера TRMNL 7.5" E-Ink."""

from pathlib import Path
import socket

# Корневые пути
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATE_FILE = DATA_DIR / "state.json"

# Параметры дисплея HINK-E075A07-A0 / GDEH075Z90 (880x528, 3-color: чёрный/белый/красный)
SCREEN_WIDTH = 880
SCREEN_HEIGHT = 528
PLANE_BYTES = (SCREEN_WIDTH * SCREEN_HEIGHT) // 8  # 58 080 байт на слой
COLOR_PLANES = 2                                   # 1-й слой: чёрный, 2-й слой: красный
FRAME_BYTES = PLANE_BYTES * COLOR_PLANES           # 116 160 байт

# Параметры HTTP-сервера и UDP-автообнаружения в локальной сети
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8090
DISCOVERY_UDP_PORT = 41890

# Версия приложения / сервера
APP_VERSION = "1.5.0"

# Допустимые режимы экрана
MODES = ("todo", "weather", "2fa", "dashboard", "agent", "focus")
MODE_LABELS = {
    "todo": "Задачи",
    "weather": "Погода",
    "2fa": "2FA",
    "dashboard": "Обзор",
    "agent": "Агент",
    "focus": "Фокус",
}

# Интервалы обновления
WEATHER_CACHE_SECONDS = 900  # 15 минут
CLOCK_REFRESH_MINUTES = 15   # бережное фоновое обновление часов для 3-color E-Ink
DEVICE_ONLINE_TIMEOUT_SECONDS = 45
DEVICE_POLL_INTERVAL_MS = 3000
DEVICE_PUSH_TIMEOUT_SECONDS = 1.5
MAX_LOGS = 60

# Хоткеи Windows (только для отображения в UI и регистрации)
HOTKEY_LIST = [
    {"combo": "Ctrl+Alt+1", "action": "todo", "label": "Экран «Задачи»"},
    {"combo": "Ctrl+Alt+2", "action": "weather", "label": "Экран «Погода»"},
    {"combo": "Ctrl+Alt+3", "action": "2fa", "label": "Экран «2FA»"},
    {"combo": "Ctrl+Alt+4", "action": "dashboard", "label": "Экран «Обзор»"},
    {"combo": "Ctrl+Alt+5", "action": "agent", "label": "Экран «Агент»"},
    {"combo": "Ctrl+Alt+6", "action": "focus", "label": "Экран «Фокус» (25/5)"},
    {"combo": "Ctrl+Alt+→", "action": "next", "label": "Следующий экран"},
    {"combo": "Ctrl+Alt+←", "action": "prev", "label": "Предыдущий экран"},
    {"combo": "Ctrl+Alt+R", "action": "refresh", "label": "Полное обновление (очистка)"},
]

# Шрифты (приоритет — встроенный Inter с кириллицей, фолбэк на системные Windows)
FONTS_DIR = Path(r"C:\Windows\Fonts")
PROJECT_FONTS_DIR = Path(__file__).resolve().parent / "assets" / "fonts"

FONT_CANDIDATES = {
    "regular": [
        PROJECT_FONTS_DIR / "Inter-SemiBold.ttf",
        PROJECT_FONTS_DIR / "Inter-Medium.ttf",
        FONTS_DIR / "verdana.ttf",
        FONTS_DIR / "arial.ttf",
    ],
    "semibold": [
        PROJECT_FONTS_DIR / "Inter-Bold.ttf",
        PROJECT_FONTS_DIR / "Inter-SemiBold.ttf",
        FONTS_DIR / "tahomabd.ttf",
        FONTS_DIR / "verdanab.ttf",
    ],
    "bold": [
        PROJECT_FONTS_DIR / "Inter-ExtraBold.ttf",
        PROJECT_FONTS_DIR / "Inter-Bold.ttf",
        FONTS_DIR / "verdanab.ttf",
        FONTS_DIR / "tahomabd.ttf",
    ],
    "light": [
        PROJECT_FONTS_DIR / "Inter-SemiBold.ttf",
        PROJECT_FONTS_DIR / "Inter-Medium.ttf",
        FONTS_DIR / "verdana.ttf",
    ],
    "mono": [
        PROJECT_FONTS_DIR / "Inter-Bold.ttf",
        FONTS_DIR / "verdanab.ttf",
        FONTS_DIR / "consolab.ttf",
    ],
    "mono_bold": [
        PROJECT_FONTS_DIR / "Inter-ExtraBold.ttf",
        PROJECT_FONTS_DIR / "Inter-Bold.ttf",
        FONTS_DIR / "verdanab.ttf",
        FONTS_DIR / "consolab.ttf",
    ],
}


def resolve_font_path(variant: str) -> str | None:
    """Возвращает путь к первому найденному шрифту заданного начертания."""
    candidates = FONT_CANDIDATES.get(variant, FONT_CANDIDATES["regular"])
    for path in candidates:
        if path.exists():
            return str(path)
    return None


def detect_lan_ip() -> str:
    """Определяет реальный LAN IPv4 (приоритет 192.168.* -> 10.* -> остальные, избегая VPN/Docker 172.*)."""
    candidates: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip or ip.startswith("127.") or ip.startswith("169.254."):
                continue
            if ip not in candidates:
                candidates.append(ip)
    except OSError:
        pass

    for prefix in ("192.168.", "10."):
        for ip in candidates:
            if ip.startswith(prefix):
                return ip
    if candidates:
        return candidates[0]

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()
