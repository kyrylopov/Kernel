"""Stream rollback files through Windows user DPAPI, without a plaintext staging file."""
from __future__ import annotations

import io
import struct

from .code_privacy import _dpapi

FORMAT = "dpapi-user-blocks-v1"
BLOCK = 1024**2
_MAX_RECORD = BLOCK + 64 * 1024
_LENGTH = struct.Struct("<I")
_ERROR = "Не удалось открыть резервную копию. Проверьте профиль Windows и целостность файла."


def context(project_id, task_id, change, side):
    if "backup_format" not in change:
        return None  # Plaintext snapshots from previous versions.
    if change["backup_format"] != FORMAT:
        raise RuntimeError("Неизвестный формат резервной копии.")
    if change["kind"] == "rename":
        side = "before"  # One snapshot is shared by the two names.
    return f"KernelCode/{FORMAT}/{project_id}/{task_id}/{change['id']}/{side}/".encode("ascii")


def _entropy(scope, rel, index):
    return scope + rel.encode("utf-8") + b"\0" + _LENGTH.pack(index)


def write_block(stream, block, scope, rel, index):
    if scope is None:
        stream.write(block)
        return
    try:
        protected = _dpapi(block, _entropy(scope, rel, index), decrypt=False)
    except OSError as exc:
        raise RuntimeError("Не удалось защитить резервную копию в Windows. Изменение отменено.") from exc
    if not protected or len(protected) > _MAX_RECORD:
        raise RuntimeError("Некорректный размер защищённой резервной копии.")
    stream.write(_LENGTH.pack(len(protected)))
    stream.write(protected)


def blocks(stream, scope, rel):
    """The caller also verifies the whole plaintext SHA-256 against the version journal."""
    if scope is None:
        while block := stream.read(BLOCK):
            yield block
        return
    index = 0
    while header := stream.read(_LENGTH.size):
        if len(header) != _LENGTH.size:
            raise RuntimeError(_ERROR)
        size, = _LENGTH.unpack(header)
        if not 0 < size <= _MAX_RECORD:
            raise RuntimeError(_ERROR)
        data = stream.read(size)
        if len(data) != size:
            raise RuntimeError(_ERROR)
        try:
            block = _dpapi(data, _entropy(scope, rel, index), decrypt=True)
        except OSError as exc:
            raise RuntimeError(_ERROR) from exc
        if not 0 < len(block) <= BLOCK:
            raise RuntimeError(_ERROR)
        yield block
        index += 1


def write_bytes(stream, raw, scope):
    for index, offset in enumerate(range(0, len(raw), BLOCK)):
        write_block(stream, raw[offset:offset + BLOCK], scope, "", index)


def decode_bytes(raw, scope, limit):
    result = bytearray()
    for block in blocks(io.BytesIO(raw), scope, ""):
        if len(result) + len(block) > limit:
            raise ValueError("Файл превышает лимит просмотра.")
        result.extend(block)
    return bytes(result)
