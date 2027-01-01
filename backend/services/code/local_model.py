"""Verify Ollama's current local-only mode and the installed model before sending project data."""
from __future__ import annotations

import json
import re

from backend import core

_STATUS_LIMIT = 16 * 1024
_TAGS_LIMIT = 4 * 1024**2
_SHOW_LIMIT = 8 * 1024**2
_STATUS_ERROR = (
    "Kernel Code не подтвердил отключение облака Ollama. "
    "Перезапустите Ollama с OLLAMA_NO_CLOUD=1. Если сервер не поддерживает /api/status, "
    "нужна версия с поддержкой проверки локального режима."
)
_MODEL_ERROR = (
    "Не удалось подтвердить локальную модель. Выберите установленную модель "
    "GGUF или Safetensors без облачного подключения."
)
_REMOTE_ERROR = "Kernel Code не работает с удалёнными моделями. Выберите локальную модель."


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate metadata field")
    return data


def _metadata(path, limit, *, model=None):
    # No user or project text is sent to any of these endpoints.
    payload = None if model is None else json.dumps({"model": model}).encode("utf-8")
    try:
        with core.ollama_request(path, data=payload, timeout=3) as response:
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Oversized metadata")
        data = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(data, dict) or "error" in data:
            raise ValueError("Invalid metadata")
        return data
    except Exception:
        # A server error can contain arbitrary data. Don't copy it into history.
        raise PermissionError(_STATUS_ERROR if path == "/api/status" else _MODEL_ERROR) from None


def _key(name):
    return name.lower().removesuffix(":latest")


def _cloud_name(name):
    return _key(name).endswith((":cloud", "-cloud", "@cloud"))


def is_remote(data):
    return any(data.get(field, "") != "" for field in ("remote_host", "remote_model"))


def _format(data):
    if is_remote(data):
        raise PermissionError(_REMOTE_ERROR)
    details = data.get("details")
    if not isinstance(details, dict):
        raise PermissionError(_MODEL_ERROR)
    fmt = details.get("format")
    if not isinstance(fmt, str) or fmt.lower() not in ("gguf", "safetensors"):
        raise PermissionError(_MODEL_ERROR)
    parent = details.get("parent_model", "")
    if not isinstance(parent, str) or _cloud_name(parent):
        raise PermissionError(_MODEL_ERROR)
    return fmt.lower()


def require_local_model(name: str) -> str:
    """Return Ollama's exact installed name. Never cache approval across requests."""
    if not isinstance(name, str) or not name.strip() or len(name) > 256:
        raise PermissionError(_MODEL_ERROR)
    name = name.strip()
    if _cloud_name(name):
        raise PermissionError(_REMOTE_ERROR)
    if not re.fullmatch(r"[a-zA-Z0-9._:/-]+", name) or "://" in name:
        raise PermissionError(_MODEL_ERROR)

    cloud = _metadata("/api/status", _STATUS_LIMIT).get("cloud")
    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
        raise PermissionError(_STATUS_ERROR)

    models = _metadata("/api/tags", _TAGS_LIMIT).get("models")
    if not isinstance(models, list):
        raise PermissionError(_MODEL_ERROR)
    matches = [item for item in models if isinstance(item, dict)
               and isinstance(item.get("name"), str) and _key(item["name"]) == _key(name)]
    if len(matches) != 1:
        raise PermissionError("Выберите однозначно определяемую локальную модель из списка установленных.")
    row = matches[0]
    exact = row["name"]
    fmt = _format(row)
    if (row.get("model", exact) != exact or type(row.get("size")) is not int or row["size"] <= 0
            or not isinstance(row.get("digest"), str)
            or not re.fullmatch(r"(?:sha256:)?[0-9a-fA-F]{64}", row["digest"])):
        raise PermissionError(_MODEL_ERROR)

    if _format(_metadata("/api/show", _SHOW_LIMIT, model=exact)) != fmt:
        raise PermissionError(_MODEL_ERROR)
    return exact
