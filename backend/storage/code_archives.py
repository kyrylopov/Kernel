"""Verify and remove only the recorded contents of a deleted task archive."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat

from backend.services.code.project_fs import checked_stat, relative_name


def _check(condition):
    if not condition:
        raise ValueError("Архив не соответствует журналу удалённой задачи.")


def _metadata(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns


def inspect_archive(store, pid, key, journal, *, verify=False):
    """Return a version, size and bounded deletion list. Never follow a journal path."""
    tid = journal.get("id")
    root = store.task_backup_dir(pid, tid)
    _check(root.name == key and journal.get("project_id") == pid)
    _check(not os.path.lexists(store.task_path(pid, tid)))
    changes = journal.get("changes")
    _check(isinstance(changes, list) and changes)
    allowed = {}
    for change in changes:
        _check(isinstance(change, dict))
        cid = change.get("id")
        _check(isinstance(cid, str) and re.fullmatch(r"[a-f0-9]{24}", cid) and cid not in allowed)
        _check(change.get("state") in ("applied", "reverted", "failed"))
        kind = change.get("kind")
        _check(kind in ("write", "create", "mkdir", "delete", "rename"))
        allowed[cid] = {"before"} if kind in ("delete", "rename") else (
            {"before", "after"} if kind == "write" else {"after"})

    version = hashlib.sha256(json.dumps(journal, allow_nan=False).encode())
    entries = []
    size = 0

    def record(*parts):
        nonlocal size
        path = store._path("backups", key, *parts)
        info = checked_stat(path)
        if stat.S_ISREG(info.st_mode):
            size += info.st_size
        entries.append((parts, info))
        version.update(json.dumps([parts, _metadata(info)]).encode())
        return path, stat.S_ISDIR(info.st_mode)

    # Reverse traversal removes children first and keeps the journal until last.
    record()
    _, directory = record("journal.json")
    _check(not directory and set(os.listdir(root)) == {"journal.json", *allowed})
    if verify:
        # Reuse undo's content verification only after consent. It understands
        # both legacy and Windows-protected versions, including directory trees.
        from backend.services.code.changes import Changes
        verifier = Changes(store, pid, tid)
    for change in changes:
        cid = change["id"]
        folder, directory = record(cid)
        _check(directory and set(os.listdir(folder)) == allowed[cid])
        for side in sorted(allowed[cid]):
            expected = change.get(side + "_hash")
            _check(isinstance(expected, str) and re.fullmatch(r"[a-f0-9]{64}", expected))
            stack = [(cid, side)]
            while stack:
                _check(len(entries) + len(stack) <= 100_000)
                parts = stack.pop()
                path, directory = record(*parts)
                if directory:
                    for name in sorted(os.listdir(path)):
                        _check(relative_name(name) == name)
                        stack.append((*parts, name))
            if verify:
                _check(verifier._verified(change, side) is not None)
    return version.digest(), size, entries


def remove_archive(store, pid, tid, entries):
    """No glob or recursive deletion. Recheck every ancestor and exact object."""
    _check(not os.path.lexists(store.task_path(pid, tid)))
    key = store.task_backup_dir(pid, tid).name
    for parts, expected in reversed(entries):
        path = store._path("backups", key, *parts)
        current = checked_stat(path)
        if stat.S_ISDIR(expected.st_mode):
            # Removing the approved children changes the directory mtime.
            _check(stat.S_ISDIR(current.st_mode) and os.path.samestat(expected, current))
            path.rmdir()
        else:
            _check(_metadata(current) == _metadata(expected))
            path.unlink()
