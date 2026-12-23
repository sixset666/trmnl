"""Чистая реализация TOTP (RFC 6238) на стандартной библиотеке Python."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import struct
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

SUPPORTED_ALGORITHMS = {
    "SHA1": hashlib.sha1,
    "SHA256": hashlib.sha256,
    "SHA512": hashlib.sha512,
}


def normalize_secret(secret: str) -> str:
    """Очищает Base32-секрет от пробелов и дефисов, переводит в верхний регистр."""
    return re.sub(r"[\s\-]+", "", secret or "").upper()


def validate_secret(secret: str) -> str:
    """Проверяет валидность Base32-секрета и возвращает нормализованную строку."""
    cleaned = normalize_secret(secret)
    if not cleaned:
        raise ValueError("Секретный ключ 2FA не может быть пустым")
    if len(cleaned) < 8:
        raise ValueError("Секретный ключ слишком короткий (минимум 8 символов Base32)")
    padded = cleaned + "=" * ((8 - len(cleaned) % 8) % 8)
    try:
        raw = base64.b32decode(padded, casefold=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Некорректный формат Base32-секрета") from exc
    if not raw:
        raise ValueError("Пустой декодированный секрет")
    return cleaned


def _decode_secret(secret: str) -> bytes:
    cleaned = validate_secret(secret)
    padded = cleaned + "=" * ((8 - len(cleaned) % 8) % 8)
    return base64.b32decode(padded, casefold=True)


def generate_totp(
    secret: str,
    period: int = 30,
    digits: int = 6,
    algorithm: str = "SHA1",
    now: float | None = None,
) -> tuple[str, int]:
    """Генерирует TOTP-код и количество секунд до окончания текущего окна.

    Возвращает кортеж (code, remaining_seconds).
    """
    if period <= 0:
        raise ValueError("Период TOTP должен быть положительным")
    if digits not in (6, 7, 8):
        raise ValueError("Поддерживается длина кода 6, 7 или 8 цифр")

    algo_name = (algorithm or "SHA1").upper()
    digest_mod = SUPPORTED_ALGORITHMS.get(algo_name)
    if digest_mod is None:
        raise ValueError(f"Неподдерживаемый алгоритм: {algorithm}")

    key = _decode_secret(secret)
    ts = int(time.time() if now is None else now)
    counter = ts // period
    remaining = period - (ts % period)

    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, digest_mod).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    otp = binary % (10**digits)
    return str(otp).zfill(digits), remaining


def format_code(code: str) -> str:
    """Форматирует код для удобного чтения на E-Ink: '123456' -> '123 456'."""
    if len(code) == 6:
        return f"{code[:3]} {code[3:]}"
    if len(code) == 8:
        return f"{code[:4]} {code[4:]}"
    return code


def parse_otpauth_uri(uri: str) -> dict[str, Any]:
    """Разбирает ссылку вида otpauth://totp/Issuer:user@example.com?secret=..."""
    raw_uri = (uri or "").strip()
    parsed = urlparse(raw_uri)
    if parsed.scheme.lower() != "otpauth":
        raise ValueError("Ожидается ссылка вида otpauth://totp/...")
    if parsed.netloc.lower() != "totp":
        raise ValueError("Поддерживается только тип otpauth://totp/ (HOTP не поддерживается)")

    params = parse_qs(parsed.query)
    secret_list = params.get("secret")
    if not secret_list:
        raise ValueError("В otpauth:// ссылке отсутствует параметр secret")
    secret = validate_secret(secret_list[0])

    label_raw = unquote(parsed.path.lstrip("/"))
    issuer_param = (params.get("issuer") or [""])[0].strip()

    if ":" in label_raw:
        label_issuer, account_label = label_raw.split(":", 1)
        issuer = issuer_param or label_issuer.strip()
        label = account_label.strip()
    else:
        issuer = issuer_param or label_raw or "Сервис"
        label = label_raw if issuer_param else ""

    period_raw = (params.get("period") or ["30"])[0]
    digits_raw = (params.get("digits") or ["6"])[0]
    algo_raw = (params.get("algorithm") or ["SHA1"])[0].upper()

    try:
        period = int(period_raw)
        digits = int(digits_raw)
    except ValueError as exc:
        raise ValueError("Некорректные параметры period или digits в otpauth://") from exc

    if algo_raw not in SUPPORTED_ALGORITHMS:
        raise ValueError(f"Неподдерживаемый алгоритм в otpauth://: {algo_raw}")
    if period <= 0:
        raise ValueError("Параметр period должен быть положительным")
    if digits not in (6, 7, 8):
        raise ValueError("Параметр digits должен быть 6, 7 или 8")

    return {
        "issuer": issuer or "Сервис",
        "label": label,
        "secret": secret,
        "period": period,
        "digits": digits,
        "algorithm": algo_raw,
    }


# ---------- Декодер Google Authenticator otpauth-migration:// (Protobuf) ----------

_MIGRATION_ALGOS = {
    0: ("SHA1", True),
    1: ("SHA1", True),
    2: ("SHA256", True),
    3: ("SHA512", True),
    4: ("MD5", False),
}

_MIGRATION_DIGITS = {
    0: 6,
    1: 6,
    2: 8,
}

_MIGRATION_TYPES = {
    0: ("TOTP", True),
    1: ("HOTP", False),
    2: ("TOTP", True),
}


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Читает protobuf varint с позиции pos."""
    result = 0
    shift = 0
    length = len(buf)
    while pos < length:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 64:
            raise ValueError("Слишком длинный varint в protobuf-пакете")
    raise ValueError("Неожиданный конец protobuf-пакета")


def _iter_protobuf_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Разбирает верхний уровень protobuf-сообщения в список (field_num, wire_type, value)."""
    fields: list[tuple[int, int, Any]] = []
    pos = 0
    length = len(buf)
    while pos < length:
        tag, pos = _read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if field_num == 0:
            raise ValueError("Некорректный номер поля 0 в protobuf")
        if wire_type == 0:  # varint
            val, pos = _read_varint(buf, pos)
            fields.append((field_num, wire_type, val))
        elif wire_type == 1:  # 64-bit
            if pos + 8 > length:
                raise ValueError("Обрезанное 64-битное поле в protobuf")
            fields.append((field_num, wire_type, buf[pos : pos + 8]))
            pos += 8
        elif wire_type == 2:  # length-delimited
            size, pos = _read_varint(buf, pos)
            if pos + size > length:
                raise ValueError("Обрезанное length-delimited поле в protobuf")
            fields.append((field_num, wire_type, buf[pos : pos + size]))
            pos += size
        elif wire_type == 5:  # 32-bit
            if pos + 4 > length:
                raise ValueError("Обрезанное 32-битное поле в protobuf")
            fields.append((field_num, wire_type, buf[pos : pos + 4]))
            pos += 4
        else:
            raise ValueError(f"Неподдерживаемый wire_type={wire_type} в protobuf")
    return fields


def _decode_migration_param(raw_bytes: bytes, now_ts: float) -> dict[str, Any]:
    secret_bytes = b""
    name = ""
    issuer = ""
    algo_num = 1
    digits_num = 1
    type_num = 2

    for fnum, wtype, val in _iter_protobuf_fields(raw_bytes):
        if fnum == 1 and wtype == 2:
            secret_bytes = val
        elif fnum == 2 and wtype == 2:
            name = val.decode("utf-8", errors="replace").strip()
        elif fnum == 3 and wtype == 2:
            issuer = val.decode("utf-8", errors="replace").strip()
        elif fnum == 4 and wtype == 0:
            algo_num = val
        elif fnum == 5 and wtype == 0:
            digits_num = val
        elif fnum == 6 and wtype == 0:
            type_num = val

    if not issuer and ":" in name:
        prefix, rest = name.split(":", 1)
        issuer = prefix.strip()
        label = rest.strip()
    else:
        label = name

    secret_b32 = base64.b32encode(secret_bytes).decode("ascii").rstrip("=") if secret_bytes else ""
    algorithm, algo_ok = _MIGRATION_ALGOS.get(algo_num, (f"UNKNOWN({algo_num})", False))
    digits = _MIGRATION_DIGITS.get(digits_num, 6)
    otp_type, type_ok = _MIGRATION_TYPES.get(type_num, (f"UNKNOWN({type_num})", False))

    warnings: list[str] = []
    supported = True
    if not type_ok:
        supported = False
        warnings.append(f"{otp_type} не поддерживается (нужен TOTP)")
    if not algo_ok:
        supported = False
        warnings.append(f"Алгоритм {algorithm} не поддерживается")
    if not secret_b32:
        supported = False
        warnings.append("Пустой секретный ключ")

    preview_code = ""
    remaining = 0
    if supported:
        try:
            code, remaining = generate_totp(
                secret_b32,
                period=30,
                digits=digits,
                algorithm=algorithm,
                now=now_ts,
            )
            preview_code = format_code(code)
        except Exception as exc:  # noqa: BLE001
            supported = False
            warnings.append(str(exc))

    return {
        "issuer": issuer or (label or "Сервис"),
        "label": label if (issuer and label != issuer) else ("" if issuer else label),
        "secret": secret_b32,
        "period": 30,
        "digits": digits,
        "algorithm": algorithm,
        "type": otp_type,
        "supported": supported,
        "warning": "; ".join(warnings),
        "preview_code": preview_code,
        "remaining": remaining,
    }


def parse_otpauth_migration(uri: str, *, now: float | None = None) -> dict[str, Any]:
    """Разбирает ссылку Google Authenticator вида otpauth-migration://offline?data=..."""
    raw_uri = (uri or "").strip()
    parsed = urlparse(raw_uri)
    if parsed.scheme.lower() != "otpauth-migration":
        raise ValueError("Ожидается ссылка вида otpauth-migration://offline?data=...")

    params = parse_qs(parsed.query, keep_blank_values=False)
    data_list = params.get("data")
    if not data_list:
        raise ValueError("В ссылке otpauth-migration:// отсутствует параметр data")

    data_b64 = unquote(data_list[0]).strip().replace(" ", "+")
    data_b64 += "=" * ((4 - len(data_b64) % 4) % 4)
    try:
        payload = base64.b64decode(data_b64)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Не удалось декодировать Base64 в параметре data") from exc

    now_ts = time.time() if now is None else now
    accounts: list[dict[str, Any]] = []
    meta = {"version": 1, "batch_size": 1, "batch_index": 0, "batch_id": 0}

    for fnum, wtype, val in _iter_protobuf_fields(payload):
        if fnum == 1 and wtype == 2:
            accounts.append(_decode_migration_param(val, now_ts))
        elif fnum == 2 and wtype == 0:
            meta["version"] = val
        elif fnum == 3 and wtype == 0:
            meta["batch_size"] = val
        elif fnum == 4 and wtype == 0:
            meta["batch_index"] = val
        elif fnum == 5 and wtype == 0:
            meta["batch_id"] = val

    return {
        "accounts": accounts,
        **meta,
    }


def parse_import_input(raw_text: str, *, now: float | None = None) -> list[dict[str, Any]]:
    """Принимает одну или несколько строк (otpauth-migration:// и/или otpauth://totp/)."""
    now_ts = time.time() if now is None else now
    lines = [ln.strip() for ln in (raw_text or "").replace("\r", "\n").split("\n") if ln.strip()]
    if not lines:
        raise ValueError("Вставьте ссылку otpauth-migration:// или otpauth://totp/")

    results: list[dict[str, Any]] = []
    for line in lines:
        low = line.lower()
        if low.startswith("otpauth-migration://"):
            parsed = parse_otpauth_migration(line, now=now_ts)
            results.extend(parsed["accounts"])
        elif low.startswith("otpauth://"):
            acc = parse_otpauth_uri(line)
            code, rem = generate_totp(
                acc["secret"],
                period=acc["period"],
                digits=acc["digits"],
                algorithm=acc["algorithm"],
                now=now_ts,
            )
            results.append(
                {
                    **acc,
                    "type": "TOTP",
                    "supported": True,
                    "warning": "",
                    "preview_code": format_code(code),
                    "remaining": rem,
                }
            )
        else:
            raise ValueError(f"Нераспознанный формат строки: {line[:48]}…")

    if not results:
        raise ValueError("В переданных данных не найдено ни одного 2FA аккаунта")
    return results
