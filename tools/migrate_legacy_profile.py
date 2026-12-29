"""Однократный перенос прежнего общего состояния в отдельный профиль владельца."""

import argparse
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.accounts import Accounts
from server.config import DATA_DIR


def migrate(directory: Path, name: str) -> Path:
    source = directory / "state.json"
    output = directory / "legacy-profile.json"
    if output.exists():
        raise ValueError("Перенос уже выполнялся: используйте существующий legacy-profile.json")
    if not source.is_file():
        raise ValueError("Прежний state.json не найден")
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Прежнее состояние имеет неверный формат")
    accounts = Accounts(directory)
    user, token = accounts.create(name)
    target = directory / "users" / user["id"] / "state.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    with output.open("x", encoding="utf-8") as out:
        json.dump({"profile": accounts.public(user), "profile_token": token,
                   "device_token": user["device_token"]}, out, ensure_ascii=False, indent=2)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--name", default="Основной")
    args = parser.parse_args()
    try:
        path = migrate(args.data_dir, args.name)
        print(f"Профиль создан. Ключи подключения сохранены локально: {path}")
        print("Исходный state.json сохранён. Импортируйте profile_token в приложении.")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Ошибка переноса: {exc}\n")
