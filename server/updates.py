"""Локальный прокси обновлений GitHub Releases для клиентов «Делюги».

Позволяет Windows .exe и Android .apk проверять и скачивать релизы из приватного
репозитория sixset666/trmnl без хранения GitHub-токена на телефоне — через уже
авторизованный `gh` на сервере (с фолбэком на прямой публичный GitHub API).
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

import requests

from .config import DATA_DIR

DEFAULT_GITHUB_REPO = "sixset666/trmnl"
CACHE_DIR = DATA_DIR / "update_cache"
RELEASE_CACHE_TTL_SEC = 300  # 5 минут

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")

_cache_lock = threading.Lock()
_release_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def normalize_repo(repo: str | None) -> str:
    cleaned = (repo or DEFAULT_GITHUB_REPO).strip().strip("/")
    if not _REPO_RE.match(cleaned):
        raise ValueError(f"Некорректное имя репозитория: {cleaned}")
    return cleaned


def _clean_version(tag: str) -> str:
    return (tag or "").strip().lstrip("vV")


def _normalize_release_json(repo: str, raw: dict[str, Any], source: str) -> dict[str, Any]:
    tag = str(raw.get("tag_name") or "")
    assets = []
    for a in raw.get("assets") or []:
        if not isinstance(a, dict):
            continue
        aid = a.get("id")
        name = str(a.get("name") or "")
        if not aid or not name:
            continue
        assets.append(
            {
                "id": int(aid),
                "name": name,
                "size": int(a.get("size") or 0),
                "content_type": str(a.get("content_type") or "application/octet-stream"),
                "download_url": str(a.get("browser_download_url") or ""),
                "api_url": str(a.get("url") or ""),
                "proxy_url": f"/api/updates/asset/{int(aid)}/{name}",
            }
        )
    return {
        "ok": True,
        "repo": repo,
        "tag": tag,
        "version": _clean_version(tag),
        "name": str(raw.get("name") or tag),
        "notes": str(raw.get("body") or ""),
        "published_at": str(raw.get("published_at") or ""),
        "html_url": str(raw.get("html_url") or ""),
        "source": source,
        "assets": assets,
    }


def _fetch_via_gh(repo: str) -> dict[str, Any]:
    proc = subprocess.run(
        ["gh", "api", f"repos/{repo}/releases/latest"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "gh api failed").strip()
        raise RuntimeError(err[:200])
    data = json.loads(proc.stdout)
    return _normalize_release_json(repo, data, source="gh_cli")


def _fetch_via_http(repo: str) -> dict[str, Any]:
    resp = requests.get(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Delugi-Server"},
        timeout=10,
    )
    resp.raise_for_status()
    return _normalize_release_json(repo, resp.json(), source="github_http")


def get_latest_release(repo: str | None = None, *, force: bool = False) -> dict[str, Any]:
    norm = normalize_repo(repo)
    now = time.time()
    with _cache_lock:
        if not force and norm in _release_cache:
            ts, cached = _release_cache[norm]
            if now - ts < RELEASE_CACHE_TTL_SEC:
                return cached

    errors: list[str] = []
    for fetcher in (_fetch_via_gh, _fetch_via_http):
        try:
            result = fetcher(norm)
            with _cache_lock:
                _release_cache[norm] = (now, result)
            return result
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))

    raise RuntimeError(f"Не удалось получить релиз {norm}: {' | '.join(errors)[:260]}")


def download_release_asset(repo: str | None, asset_id: int, filename: str) -> Path:
    norm = normalize_repo(repo)
    safe_name = _FILENAME_SAFE_RE.sub("_", filename or f"asset_{asset_id}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = CACHE_DIR / f"{int(asset_id)}_{safe_name}"
    if target.exists() and target.stat().st_size > 100_000:
        return target

    tmp = target.with_suffix(target.suffix + ".tmp")

    # 1. Пробуем через авторизованный gh api (работает для приватных реп)
    try:
        with open(tmp, "wb") as out_f:
            proc = subprocess.run(
                [
                    "gh",
                    "api",
                    "-H",
                    "Accept: application/octet-stream",
                    f"repos/{norm}/releases/assets/{int(asset_id)}",
                ],
                stdout=out_f,
                stderr=subprocess.PIPE,
                timeout=180,
                check=False,
            )
        if proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 100_000:
            tmp.replace(target)
            return target
    except Exception:  # noqa: BLE001
        pass

    if tmp.exists():
        tmp.unlink(missing_ok=True)

    # 2. Фолбэк: прямой публичный URL из GitHub API
    resp = requests.get(
        f"https://api.github.com/repos/{norm}/releases/assets/{int(asset_id)}",
        headers={"Accept": "application/octet-stream", "User-Agent": "Delugi-Server"},
        allow_redirects=True,
        stream=True,
        timeout=180,
    )
    resp.raise_for_status()
    with open(tmp, "wb") as out_f:
        for chunk in resp.iter_content(chunk_size=128 * 1024):
            if chunk:
                out_f.write(chunk)
    tmp.replace(target)
    return target
