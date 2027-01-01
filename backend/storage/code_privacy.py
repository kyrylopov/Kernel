"""Protect the sensitive fields of a Kernel Code task with Windows user DPAPI."""
from __future__ import annotations

import base64
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import json
import os


_FORMAT = "dpapi-user-v1"
_UI_FORBIDDEN = 0x01


class _Blob(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("data", ct.c_void_p)]

    @classmethod
    def wrap(cls, value: bytes):
        # Both inputs are read only. The caller keeps the bytes alive across the call.
        return cls(len(value), ct.cast(ct.c_char_p(value), ct.c_void_p))


@lru_cache(maxsize=1)
def _windows_api():
    crypt = ct.WinDLL("crypt32.dll", use_last_error=True, winmode=0x800)
    free = ct.WinDLL("kernel32.dll", use_last_error=True, winmode=0x800).LocalFree
    blob = ct.POINTER(_Blob)
    # Description is optional and NULL in both calls. No machine-wide key or UI.
    for fn in (crypt.CryptProtectData, crypt.CryptUnprotectData):
        fn.argtypes = [blob, ct.c_void_p, blob, ct.c_void_p, ct.c_void_p, wt.DWORD, blob]
        fn.restype = wt.BOOL
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    return crypt, free


def _dpapi(raw: bytes, context: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Защищённая история доступна только в исходном профиле Windows.")
    crypt, free = _windows_api()
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    source, entropy, output = _Blob.wrap(raw), _Blob.wrap(context), _Blob()
    if not fn(ct.byref(source), None, ct.byref(entropy), None, None, _UI_FORBIDDEN, ct.byref(output)):
        raise ct.WinError(ct.get_last_error())
    try:
        return ct.string_at(output.data, output.size)
    finally:
        if decrypt:
            ct.memset(output.data, 0, output.size)
        free(output.data)


def _context(task):
    # Public context, not a key. Bind the protected history to its particular revision.
    return f"KernelCode/{_FORMAT}/{task['project_id']}/{task['id']}/{task['revision']}".encode("ascii")


def _json_bytes(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")


def protect_history(task, limit):
    if "protected_history" in task:
        raise ValueError("Повторная упаковка истории задачи запрещена.")
    public = task.copy()
    history = _json_bytes({k: public.pop(k) for k in ("title", "messages")})
    # The outer JSON gains ', ' and loses two braces when merging both dictionaries.
    if len(history) + len(_json_bytes(public)) > limit:
        raise RuntimeError("Превышен размер файла Kernel Code. Уменьшите вложения или создайте новую задачу.")
    if os.name != "nt":
        return task  # Non-Windows development environments retain the legacy format.
    try:
        protected = _dpapi(history, _context(task), decrypt=False)
    except OSError as exc:
        raise RuntimeError("Не удалось зашифровать историю задачи в Windows. Запись отменена.") from exc
    public["protected_history"] = {"format": _FORMAT, "data": base64.b64encode(protected).decode("ascii")}
    return public


def restore_history(stored, limit):
    if "protected_history" not in stored:
        return stored  # Existing tasks are upgraded only on their next successful save.
    public = stored.copy()
    envelope = public.pop("protected_history")
    if (not isinstance(envelope, dict) or envelope.get("format") != _FORMAT
            or not isinstance(envelope.get("data"), str) or not envelope["data"]
            or "title" in public or "messages" in public or type(public.get("revision")) is not int):
        raise ValueError("Неизвестный или повреждённый формат защищённой истории.")
    try:
        protected = base64.b64decode(envelope["data"], validate=True)
        raw = _dpapi(protected, _context(public), decrypt=True)
        if len(raw) + len(_json_bytes(public)) > limit:
            raise ValueError
        history = json.loads(raw.decode("utf-8"))
        if not isinstance(history, dict) or history.keys() != {"title", "messages"}:
            raise ValueError
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("Не удалось открыть историю задачи. Проверьте профиль Windows и целостность файла.") from exc
    return {**public, **history}
