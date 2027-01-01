"""Materialize only safe text files in the new AppContainer. Never merge its output."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import os
from pathlib import Path

from .project_fs import ProjectFS, MAX_VIEW_BYTES, checked_bytes, decode_text
from .win_container import Container

MAX_COPY_BYTES = 64 * 1024**2
MAX_ENTRIES = 6000


def _environment(box, executable):
    system = Path(os.environ["SystemRoot"]) / "System32"
    paths = [system, system / "WindowsPowerShell" / "v1.0"]
    if Path(executable).name.lower() in ("python.exe", "python3.exe", "py.exe"):
        paths.append(Path(executable).parent)
    env = {k: os.environ[k] for k in ("SystemRoot", "windir", "ProgramData", "SystemDrive",
                                         "ProgramFiles", "ProgramFiles(x86)") if k in os.environ}
    env.update({k: str(box.temp) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")})
    env.update(COMSPEC=str(system / "cmd.exe"), PATH=os.pathsep.join(map(str, paths)),
               PATHEXT=".COM;.EXE;.BAT;.CMD", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
               PYTHONNOUSERSITE="1", TERM="dumb")
    return env


def _stage(run, plan, dest):
    fs = ProjectFS(plan.root)
    run.check_project(fs)
    if fs.identity != plan.root_identity:
        raise PermissionError("Выбранная папка изменилась.")
    expected = {Path(p): identity[-1] for p, identity in plan.files if Path(p).is_relative_to(fs.root)}
    copied = {}
    total = 0
    errors = []
    for rel, size, directory in fs.walk(MAX_ENTRIES, errors):
        run.check()
        path = fs.resolve(rel, must_exist=True)
        dst = dest / rel
        if directory:
            dst.mkdir()
            continue
        # A binary executable can enter the copy only as the exact approved target.
        binary = (path == Path(plan.argv[0]) and path in expected
                  and path.suffix.lower() in (".exe", ".com"))
        limit = MAX_COPY_BYTES if binary else MAX_VIEW_BYTES
        if size > limit:
            continue
        data = checked_bytes(path, limit)
        if not binary:
            try:
                decode_text(data)
            except (PermissionError, ValueError):
                continue
        total += len(data)
        if total > MAX_COPY_BYTES:
            raise PermissionError("Копия проекта превышает 64 МиБ. Выберите меньшую папку.")
        if path in expected:
            if hashlib.sha256(data).hexdigest() != expected[path]:
                raise PermissionError("После подтверждения файл изменился.")
            copied[str(path)] = str(dst)
        with dst.open("xb") as stream:
            stream.write(data)
    if errors:
        raise PermissionError("Не удалось полностью проверить дерево проекта для изоляции.")
    if len(copied) != len(expected):
        raise PermissionError("Файл запуска или теста исключён из безопасной копии проекта.")
    plan.verify()
    run.check_project()
    run.check()
    # Do not perform text substitutions inside commands. Only replace positional file arguments.
    return replace(plan, argv=tuple(copied.get(arg, arg) for arg in plan.argv))


def start_isolated(run, plan):
    if os.name != "nt" or plan.html:
        raise PermissionError("Для запуска требуется изолированный процесс Windows AppContainer.")
    box = Container()
    try:
        box.create()
        prepared = _stage(run, plan, box.work)
        return box.spawn(prepared.argv[0], prepared.command(), _environment(box, prepared.argv[0]))
    except BaseException as exc:
        box.close()
        if isinstance(exc, OSError) and not isinstance(exc, (PermissionError, InterruptedError)):
            raise PermissionError("Windows не смогла выполнить команду в AppContainer. "
                                  "Запуск без изоляции запрещён. " + str(exc)) from exc
        raise
