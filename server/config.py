"""Конфигурация локального сервера TRMNL 7.5" E-Ink."""

from pathlib import Path
import socket

# Корневые пути
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
STATE_FILE = DATA_DIR / "state.json"

# Параметры дисплея Waveshare 7.5" V2 (ч/б, 1 бит на пиксель)
SCREEN_WIDTH = 800
SCREEN_HEIGHT = 480
FRAME_BYTES = (SCREEN_WIDTH * SCREEN_HEIGHT) // 8  # 48000 байт

# Параметры HTTP-сервера
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8090

# Допустимые режимы экрана
MODES = ("todo", "weather", "2fa", "dashboard", "agent")
MODE_LABELS = {
    "todo": "Задачи",
    "weather": "Погода",
    "2fa": "2FA",
    "dashboard": "Обзор",
    "agent": "Агент",
}

# Интервалы обновления
WEATHER_CACHE_SECONDS = 900  # 15 минут
DEVICE_ONLINE_TIMEOUT_SECONDS = 25
DEVICE_POLL_INTERVAL_MS = 2000
DEVICE_PUSH_TIMEOUT_SECONDS = 1.5
MAX_LOGS = 60

# Хоткеи Windows (только для отображения в UI и регистрации)
HOTKEY_LIST = [
    {"combo": "Ctrl+Alt+1", "action": "todo", "label": "Экран «Задачи»"},
    {"combo": "Ctrl+Alt+2", "action": "weather", "label": "Экран «Погода»"},
    {"combo": "Ctrl+Alt+3", "action": "2fa", "label": "Экран «2FA»"},
    {"combo": "Ctrl+Alt+4", "action": "dashboard", "label": "Экран «Обзор»"},
    {"combo": "Ctrl+Alt+5", "action": "agent", "label": "Экран «Агент»"},
    {"combo": "Ctrl+Alt+→", "action": "next", "label": "Следующий экран"},
    {"combo": "Ctrl+Alt+←", "action": "prev", "label": "Предыдущий экран"},
    {"combo": "Ctrl+Alt+R", "action": "refresh", "label": "Полное обновление (очистка)"},
]

# Шрифты Windows (с фолбэком)
FONTS_DIR = Path(r"C:\Windows\Fonts")

FONT_CANDIDATES = {
    "regular": [
        FONTS_DIR / "segoeui.ttf",
        FONTS_DIR / "arial.ttf",
        FONTS_DIR / "tahoma.ttf",
    ],
    "bold": [
        FONTS_DIR / "segoeuib.ttf",
        FONTS_DIR / "arialbd.ttf",
        FONTS_DIR / "tahomabd.ttf",
    ],
    "light": [
        FONTS_DIR / "segoeuisl.ttf",
        FONTS_DIR / "segoeuil.ttf",
        FONTS_DIR / "segoeui.ttf",
        FONTS_DIR / "arial.ttf",
    ],
    "mono": [
        FONTS_DIR / "CascadiaMono.ttf",
        FONTS_DIR / "consola.ttf",
        FONTS_DIR / "arial.ttf",
    ],
    "mono_bold": [
        FONTS_DIR / "consolab.ttf",
        FONTS_DIR / "CascadiaMono.ttf",
        FONTS_DIR / "arialbd.ttf",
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
    """Определяет локальный IP-адрес ПК в LAN для настройки прошивки ESP32."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return "127.0.0.1"
    finally:
        sock.close()
