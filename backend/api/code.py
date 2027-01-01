"""Kernel Code bridge. Only the native folder picker can register a project."""
from __future__ import annotations

import functools
import inspect
import json
import threading
import time

from backend import core
from backend.services.code import local_model
from backend.services.code.agent import AgentEngine, SaveError
from backend.services.code.approvals import ApprovalQueue, Run
from backend.services.code.project_fs import ProjectFS
from backend.services.code.protocol import clean
from backend.services.code.terminal import TerminalManager, shell_plan
from backend.services.code.tools import change, confirm_process
from backend.storage.code_store import CodeStore, ProjectReplaced

LIMITS = {"attachment_bytes": 12 * 1024**2, "total_attachment_bytes": 16 * 1024**2,
          "task_bytes": 24 * 1024**2, "count": 50, "text_chars": 8000}


def _endpoint(method):
    @functools.wraps(method)
    def invoke(self, *args, **kwargs):
        try:
            if getattr(self, "_code_origin_trusted", True) is not True:
                raise RuntimeError("Защита окна ещё не готова. Повторите действие.")
            if self._code_closed:
                raise RuntimeError("Kernel Code закрыт.")
            if self._code_store is None and method.__name__ == "code_bootstrap":
                self._open_code_store()
            if self._code_store is None:
                raise RuntimeError("Хранилище Kernel Code недоступно.")
            return method(self, *args, **kwargs)
        except Exception as exc:
            return {"ok": False, "error": clean(exc) or "Ошибка Kernel Code."}
    # WebView uses the full argument specification to build JS methods.
    invoke.__signature__ = inspect.signature(method)
    return invoke


class CodeAPIMixin:
    def _init_code(self):
        self._code_lock = threading.RLock()
        self._code_closed = False
        self._code_closing = set()
        self._code_runs = {}
        # Grants are bound to a specific folder and live only for this open session.
        self._code_editable = {}
        self._code_approvals = ApprovalQueue(self._code_emit)
        self._code_terminal = TerminalManager(self._code_emit)
        self._code_agent = AgentEngine(self)
        self._code_replaced = None  # (path, identity) of a picked folder that awaits the user's consent
        self._code_store = None
        self._open_code_store()

    def _open_code_store(self):
        # A failed startup must not permanently disable the workspace's Retry button.
        with self._code_lock:
            if self._code_store is not None or self._code_closed:
                return
            try:
                self._code_store = CodeStore()
            except Exception as exc:
                core.log_error("Kernel Code storage", type(exc).__name__)

    def _shutdown_code(self):
        with self._code_lock:
            if self._code_closed:
                return
            self._code_closed = True
            self._code_editable.clear()
            self._code_approvals.cancel()
        self._code_stop_work()

    def _code_emit(self, event, detail):
        if self._code_closed or getattr(self, "_code_origin_trusted", True) is not True:
            return
        try:
            self._emit(event, {"project_id": None, "task_id": None, "run_id": None, **detail})
        except Exception as exc:
            core.log_error("Kernel Code event", type(exc).__name__)

    def _code_project(self, project_id):
        project = self._code_store.get_project(project_id)
        if not project:
            raise ValueError("Проект не открыт.")
        return project

    def _code_read_only(self, project):
        with self._code_lock:
            return self._code_editable.get(project["id"]) != project["identity"]

    @_endpoint
    def code_set_read_only(self, project_id, read_only):
        if type(read_only) is not bool:
            raise ValueError("Укажите режим доступа к проекту.")
        with self._code_lock:
            project = self._code_project(project_id)
            if self._code_closed or self._code_store.load_projects()["active_project_id"] != project_id:
                raise PermissionError("Выберите проект перед сменой режима.")
            if (any(pid == project_id for pid, _ in self._code_closing)
                    or any(r.project_id == project_id for r in self._code_runs.values())):
                raise RuntimeError("Дождитесь завершения активных задач проекта.")
            with self._code_terminal.lock:
                if any(e.owner["project_id"] == project_id and not e.ready.is_set()
                       for e in self._code_terminal.entries.values()):
                    raise RuntimeError("Сначала остановите программы проекта.")
            if read_only:
                self._code_editable.pop(project_id, None)
            else:
                self._code_editable[project_id] = project["identity"]
            return {"ok": True, "read_only": read_only}

    def _code_task(self, project_id, task_id):
        self._code_project(project_id)
        task = self._code_store.get_task(project_id, task_id)
        if not task:
            raise ValueError("Задача не найдена в этом проекте.")
        return task

    def _code_message(self, run, role, text="", **kwargs):
        with self._code_lock:
            try:
                task = self._code_task(run.project_id, run.task_id)
                return self._code_store.append_message(task, role, text, context_scope=run.context_scope, **kwargs)
            except Exception as exc:
                raise SaveError("Ошибка сохранения сообщения.") from exc

    def _code_reserve(self, project_id, task_id=None):
        with self._code_lock:
            if (self._code_closed or (project_id, None) in self._code_closing
                    or (project_id, task_id) in self._code_closing):
                raise RuntimeError("Работа с проектом завершается.")
            project = self._code_project(project_id)
            if task_id is not None:
                self._code_task(project_id, task_id)
                if any(r.task_id == task_id for r in self._code_runs.values()):
                    raise RuntimeError("Задача уже выполняется.")
            if len(self._code_runs) >= 8:
                raise RuntimeError("Дождитесь завершения активных задач.")
            run = Run(project_id, task_id, project["path"], dict(self.settings), dict(self.developer_settings),
                      project_identity=project["identity"], read_only=self._code_read_only(project),
                      policy_id=ProjectFS(project["path"]).policy_id)
            self._code_runs[run.run_id] = run
            return run

    def _code_release(self, run):
        with self._code_lock:
            self._code_runs.pop(run.run_id, None)

    def _code_live(self, run, process=False, write=False):
        with self._code_lock:
            run.check()
            if getattr(self, "_code_origin_trusted", True) is not True:
                raise PermissionError("Не удалось подтвердить безопасность окна.")
            if self._code_closed or self._code_runs.get(run.run_id) is not run:
                raise InterruptedError("Запуск уже завершён.")
            project = self._code_project(run.project_id)
            run.check_project()
            if project["path"] != run.root or project["identity"] != run.project_identity:
                raise PermissionError("Выбранная папка изменилась.")
            if (process or write) and (run.read_only or self._code_read_only(project)):
                raise PermissionError("Проект открыт только для чтения. Правки и запуск команд отключены.")
            if run.task_id is not None:
                self._code_task(run.project_id, run.task_id)
            if process and (self.developer_settings.get("force_offline") or run.developer.get("force_offline")):
                raise PermissionError("В автономном режиме запуск процессов запрещён.")
            if run.thread is not None and not run.developer.get("mock_mode") and (
                    self.developer_settings.get("mock_mode") or self.developer_settings.get("force_offline")):
                raise InterruptedError("Изменился режим разработчика. Запустите задачу заново.")

    def _code_stop_work(self, project_id=None, task_id=None, run_id=None):
        with self._code_lock:
            runs = [r for r in self._code_runs.values()
                    if (project_id is None or r.project_id == project_id)
                    and (task_id is None or r.task_id == task_id)
                    and (run_id is None or r.run_id == run_id)]
            for run in runs:
                self._code_approvals.cancel(run)
        for run in runs:
            if run.response is not None:
                # A blocking socket read must not hold up the WebView thread.
                def close_response(response):
                    try:
                        response.close()
                    except Exception:
                        pass
                threading.Thread(target=close_response, args=(run.response,), daemon=True).start()
        exited = self._code_terminal.stop_all(project_id, task_id, run_id)
        deadline = time.monotonic() + 3
        for run in runs:
            if run.thread and run.thread.is_alive() and run.thread != threading.current_thread():
                run.thread.join(max(0, deadline - time.monotonic()))
        with self._code_lock:
            return exited and not any(r.run_id in self._code_runs for r in runs)

    def _code_detach(self, project_id, task_id=None):
        key = (project_id, task_id)
        with self._code_lock:
            if key in self._code_closing:
                raise RuntimeError("Операция уже выполняется.")
            self._code_closing.add(key)
        try:
            if not self._code_stop_work(project_id, task_id):
                raise RuntimeError("Дождитесь остановки всех задач и процессов.")
            with self._code_lock:
                if task_id is None:
                    self._code_store.close_project(project_id)
                    self._code_editable.pop(project_id, None)
                elif not self._code_store.delete_task(project_id, task_id):
                    raise ValueError("Задача не найдена.")
        finally:
            with self._code_lock:
                self._code_closing.discard(key)

    def _shared_code_model(self):
        return self.settings.get("model") or self._code_store.get_code_model()

    def _code_online(self):
        return not any(self.developer_settings.get(k) for k in ("mock_mode", "force_offline"))

    @staticmethod
    def _code_brief(task):
        return {k: task[k] for k in ("id", "title", "created", "updated")} | {
            "message_count": len(task["messages"]), "change_count": len(task["changes"])}

    @_endpoint
    def code_bootstrap(self):
        data = self._code_store.load_projects()
        active_id = data["active_project_id"]
        projects, tasks, damaged, last = [], [], [], None
        for project in data["projects"]:
            entry = {**project, "missing": False, "task_count": 0, "read_only": True}
            try:
                entry["read_only"] = self._code_read_only(self._code_project(project["id"]))
                entry["task_count"] = self._code_store.count_tasks(project["id"])
                if project["id"] == active_id:
                    tasks = self._code_store.list_tasks(active_id, damaged)
                    last = project.get("last_task_id")
                    if tasks and not any(t["id"] == last for t in tasks):
                        last = tasks[0]["id"]
            except Exception as exc:
                entry.update(missing=True, error=clean(exc))
                if project["id"] == active_id:
                    active_id = None
            projects.append(entry)
        with self._code_lock:
            runs = [r.owner() for r in self._code_runs.values()]
        return {"ok": True, "projects": projects, "active_project_id": active_id, "tasks": tasks,
                "damaged_tasks": damaged, "active_task_id": last, "model": self._shared_code_model(),
                "ollama": {"running": self._code_online() and bool(core.is_running())},
                "limits": dict(LIMITS), "runs": runs}

    @_endpoint
    def code_pick_project_folder(self):
        if not self._window:
            raise RuntimeError("Окно ещё не готово.")
        import webview
        dialog = getattr(webview, "FileDialog", None)
        chosen = self._window.create_file_dialog(dialog.FOLDER if dialog else webview.FOLDER_DIALOG)
        if not chosen:
            return {"ok": False, "cancelled": True}
        return self._code_open_project(str(chosen[0] if isinstance(chosen, (tuple, list)) else chosen))

    @_endpoint
    def code_confirm_project_folder(self):
        """Open the replaced folder the user has just picked. The path never comes from the WebView."""
        if self._code_replaced is None:
            raise ValueError("Сначала выберите папку проекта.")
        return self._code_open_project(*self._code_replaced)

    @_endpoint
    def _code_open_project(self, path, accepted=None):
        self._code_replaced = None
        fs = ProjectFS(path)
        try:
            project = self._code_store.add_project(path, fs.summary(include_readme=False), accepted)
        except ProjectReplaced as exc:
            self._code_replaced = (path, fs.identity)
            return {"ok": False, "replaced": True, "error": str(exc)}
        if accepted is not None:
            with self._code_lock:
                self._code_editable.pop(project["id"], None)
        reply = self.code_select_project(project["id"])
        if reply.get("ok"):
            self._code_emit("code_project_changed", {"project_id": project["id"], "project": reply["project"]})
        return reply

    @_endpoint
    def code_close_project(self, project_id):
        if not any(p["id"] == project_id for p in self._code_store.list_projects()):
            raise ValueError("Проект не открыт.")
        self._code_detach(project_id)
        self._code_emit("code_project_changed", {"project_id": project_id, "closed": project_id})
        return {"ok": True}

    @_endpoint
    def code_select_project(self, project_id):
        project = self._code_project(project_id)
        self._code_store.set_active_project(project_id)
        damaged = []
        tasks = self._code_store.list_tasks(project_id, damaged)
        selected = next((t for t in tasks if t["id"] == project.get("last_task_id")),
                        tasks[0] if tasks else None)
        task = self._code_task(project_id, selected["id"]) if selected else None
        return {"ok": True, "project": {**project, "read_only": self._code_read_only(project)},
                "tasks": tasks, "damaged_tasks": damaged, "task": task}

    @_endpoint
    def code_project_tree(self, project_id):
        project = self._code_project(project_id)
        errors = []
        fs = ProjectFS(project["path"])
        tree = fs.tree(4000, errors=errors)
        return {"ok": True, "tree": tree, "empty": not tree, "path": project["path"],
                "analysis": {k: v for k, v in fs.summary(include_readme=False).items() if k != "readme"}, "errors": errors,
                "error": "; ".join(errors) if errors and not tree else None}

    @_endpoint
    def code_read_file(self, project_id, rel_path):
        return ProjectFS(self._code_project(project_id)["path"]).read_for_viewer(rel_path)

    @_endpoint
    def code_create_task(self, project_id, title=None):
        if title is not None and not isinstance(title, str):
            raise ValueError("Неверное название.")
        with self._code_lock:
            task = self._code_store.create_task(project_id, clean(title or "Новая задача"), self._shared_code_model())
        self._code_emit("code_task_changed", {"project_id": project_id, "task_id": task["id"],
                                              "task": self._code_brief(task)})
        return {"ok": True, "task": task}

    @_endpoint
    def code_select_task(self, project_id, task_id):
        task = self._code_task(project_id, task_id)
        self._code_store.set_active_project(project_id)
        self._code_store.update_project(project_id, last_task_id=task_id)
        return {"ok": True, "task": task}

    @_endpoint
    def code_get_task(self, project_id, task_id):
        return {"ok": True, "task": self._code_task(project_id, task_id)}

    @_endpoint
    def code_rename_task(self, project_id, task_id, title):
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Введите название задачи.")
        with self._code_lock:
            task = self._code_task(project_id, task_id)
            task["title"] = clean(title.strip())[:120]
            self._code_store.save_task(task)
        self._code_emit("code_task_changed", {"project_id": project_id, "task_id": task_id,
                                              "task": self._code_brief(task)})
        return {"ok": True, "task": task}

    @_endpoint
    def code_delete_task(self, project_id, task_id):
        task = self._code_task(project_id, task_id)
        self._code_detach(project_id, task_id)
        terminal = self._code_terminal
        with terminal.lock:
            for entry in list(terminal.entries.values()):
                if (entry.owner["project_id"] == project_id and entry.owner["task_id"] == task_id
                        and entry.ready.is_set()):
                    terminal.entries.pop(entry.command_id, None)
        self._code_emit("code_task_deleted", {"project_id": project_id, "task_id": task_id})
        return {"ok": True, "archived": bool(task["changes"])}

    @_endpoint
    def code_preview_archives(self, project_id, task_id):
        return {"ok": True, **self._code_store.preview_archives(project_id, task_id)}

    @_endpoint
    def code_purge_archives(self, project_id, request_id, approved):
        removed = self._code_store.purge_archives(project_id, request_id, approved)
        return {"ok": True, "removed": removed}

    @_endpoint
    def code_clear_history(self, project_id, task_id):
        terminal = self._code_terminal
        with self._code_lock:
            if ((project_id, None) in self._code_closing or (project_id, task_id) in self._code_closing or
                    any(r.project_id == project_id and r.task_id == task_id for r in self._code_runs.values())):
                raise RuntimeError("Сначала завершите работу над задачей.")
            # A background program may still be running after the agent has finished.
            with terminal.lock:
                owned = [e for e in terminal.entries.values()
                         if e.owner["project_id"] == project_id and e.owner["task_id"] == task_id]
                if any(not e.ready.is_set() for e in owned):
                    raise RuntimeError("Сначала остановите программы этой задачи.")
            task = self._code_store.clear_history(project_id, task_id)
            with terminal.lock:
                for entry in owned:
                    terminal.entries.pop(entry.command_id, None)
        self._code_emit("code_task_changed", {"project_id": project_id, "task_id": task_id,
                                              "task": self._code_brief(task)})
        return {"ok": True, "task": task}

    @_endpoint
    def code_set_model(self, model):
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Выберите модель.")
        return {**self.update_setting("model", model.strip()), "model": model.strip()}

    @_endpoint
    def code_get_model(self):
        return {"ok": True, "model": self._shared_code_model()}

    @_endpoint
    def code_model_capabilities(self, model=None):
        selected = model or self._shared_code_model()
        caps = None
        if self._code_online() and selected:
            selected = local_model.require_local_model(selected)
            caps = core.model_capabilities(selected)
        return {"ok": caps is not None, "model": selected, "unknown": caps is None,
                "capabilities": sorted(caps or []),
                **{name: name in (caps or ()) for name in ("vision", "tools", "thinking")}}

    @_endpoint
    def code_refresh_models(self):
        if self._code_online() and not core.is_running() and core.find_ollama():
            core.start_ollama()
        running = self._code_online() and bool(core.is_running())
        installed = sorted(core.installed_models()) if running else []
        return {"ok": True, "running": running, "models": self._all_models(installed),
                "installed": installed}

    @staticmethod
    def _code_image(raw):
        # The bridge's kind and the file extension alone are not a file type.
        if (raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
                or (raw.startswith(b"BM") and len(raw) >= 26 and int.from_bytes(raw[2:6], "little") == len(raw))
                or (raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
                or raw[4:12] in (b"ftypavif", b"ftypavis")):
            return
        raise ValueError("Не удалось подтвердить формат изображения.")

    def _code_attachments(self, attachments):
        if not isinstance(attachments, list) or len(attachments) > LIMITS["count"]:
            raise ValueError("Недопустимый список вложений.")
        total = 0
        for item in attachments:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ValueError("Некорректное вложение.")
            name = item["name"]
            if (not name.strip() or len(name) > 255 or name in (".", "..") or
                    any(c in name for c in "/\\:\0\r\n")):
                raise ValueError("Укажите имя вложения без пути.")
            if ProjectFS.is_secret(name):
                raise PermissionError("Файл с секретами нельзя прикрепить к задаче.")
            data, text = item.get("data", ""), item.get("text", "")
            if not isinstance(data, str) or not isinstance(text, str):
                raise ValueError("Неверный формат вложения.")
            padding = 2 if data.endswith("==") else 1 if data.endswith("=") else 0
            size = max(0, len(data) * 3 // 4 - padding) + len(text.encode("utf-8"))
            total += size
            if size > LIMITS["attachment_bytes"] or total > LIMITS["total_attachment_bytes"]:
                raise ValueError("Вложение превышает 12 МиБ или суммарный предел 16 МиБ.")
        images, names, files = self._prepare_attachments(attachments, check_image=self._code_image)
        for file in files:
            if clean(file["content"]) != file["content"]:
                raise PermissionError("Вложение содержит конфиденциальные данные.")
        return images, names, files

    def _code_snapshot(self, run, images):
        settings = run.settings
        settings["model"] = settings.get("model") or self._code_store.get_code_model()
        settings.setdefault("thinking_level", self._code_store.load_settings().get("thinking_level"))
        if run.developer.get("mock_mode"):
            return
        if not self._code_online():
            raise RuntimeError("В автономном режиме модель отключена.")
        if not settings["model"]:
            raise ValueError("Выберите модель для Kernel Code.")
        if not core.is_running():
            raise RuntimeError("Запустите Ollama для работы с моделью.")
        selected = local_model.require_local_model(settings["model"])
        caps = core.model_capabilities(selected)
        if images and caps is not None and "vision" not in caps:
            raise ValueError("Выбранная модель не поддерживает изображения.")
        settings.update(model=selected, capabilities=caps, model_context=core.model_context_limit(selected))

    @_endpoint
    def code_send(self, project_id, task_id, text, attachments=None):
        if not isinstance(text, str) or (not text.strip() and not attachments):
            raise ValueError("Введите задачу или прикрепите файл.")
        if len(text) > LIMITS["text_chars"]:
            raise ValueError("Сообщение превышает 8000 символов.")
        if not isinstance(task_id, str):
            raise ValueError("Укажите задачу.")
        run = self._code_reserve(project_id, task_id)
        try:
            images, names, files = self._code_attachments([] if attachments is None else attachments)
            self._code_snapshot(run, images)
            prompt = clean(text.strip()) or "Посмотри прикреплённые материалы."
            with self._code_lock:
                run.check()
                task = self._code_task(project_id, task_id)
                incoming = {"text": prompt, "files": files, "images": images, "image_names": names}
                size = len(json.dumps([*task["messages"], incoming], ensure_ascii=False).encode("utf-8"))
                if size > LIMITS["task_bytes"]:
                    raise ValueError("Достигнут лимит хранения задачи. Создайте новую задачу.")
                if task["title"] == "Новая задача":
                    task["title"] = " ".join(prompt.split())[:60]
                task["model"] = run.settings["model"]
                self._code_agent.start(run, task, prompt, files, images, names)
            return {"ok": True, "display_text": prompt, **run.owner()}
        except Exception:
            self._code_release(run)
            raise

    @_endpoint
    def code_stop(self, task_id):
        if not isinstance(task_id, str):
            raise ValueError("Укажите задачу.")
        with self._code_lock:
            run = next((r for r in self._code_runs.values() if r.task_id == task_id), None)
            if not run:
                return {"ok": True, "stopped": False}
            self._code_approvals.cancel(run)
        if not self._code_stop_work(run.project_id, task_id, run.run_id):
            return {"ok": False, "stopped": False, **run.owner(),
                    "error": "Остановка ещё не подтверждена. Дождитесь завершения или повторите попытку."}
        return {"ok": True, "stopped": True, **run.owner()}

    @_endpoint
    def code_approve(self, request_id, approved):
        if self._code_approvals.answer(request_id, approved):
            return {"ok": True}
        return {"ok": False, "error": "Ответ неверен или запрос уже закрыт."}

    @_endpoint
    def code_run_command(self, project_id, command):
        run = self._code_reserve(project_id)
        try:
            self._code_live(run, process=True)
            plan = shell_plan(run.root, command)
            if not confirm_process(self, run, "manual", [plan], command):
                return {"ok": False, "error": "Команда не подтверждена."}
            entry, _ = self._code_terminal.start(run, plan, command)
            return {"ok": True, "command_id": entry.command_id, **run.owner()}
        finally:
            self._code_release(run)

    def _code_command_project(self, command_id):
        pid = self._code_store.load_projects()["active_project_id"]
        project = self._code_project(pid)
        entry = self._code_terminal._owned(command_id, pid)
        # Manual commands are project-wide. An agent's output and controls
        # belong only to the selected task, including after the run finishes.
        task_id = entry.owner["task_id"]
        if task_id is not None and task_id != project.get("last_task_id"):
            raise PermissionError("Команда не принадлежит выбранной задаче.")
        return pid

    @_endpoint
    def code_stop_command(self, command_id):
        return self._code_terminal.stop(command_id, self._code_command_project(command_id))

    @_endpoint
    def code_terminal_output(self, command_id):
        return self._code_terminal.output(command_id, self._code_command_project(command_id))

    @_endpoint
    def code_list_changes(self, project_id, task_id):
        return {"ok": True, "changes": self._code_task(project_id, task_id)["changes"]}

    @_endpoint
    def code_get_diff(self, project_id, task_id, change_id):
        from backend.services.code.changes import Changes
        task = self._code_task(project_id, task_id)
        item = next((c for c in task["changes"] if c["id"] == change_id), None)
        if not item:
            raise ValueError("Изменение не найдено.")
        return {"ok": True, "change": item,
                "diff": Changes(self._code_store, project_id, task_id).diff_change(change_id)}

    @_endpoint
    def code_revert_change(self, project_id, task_id, change_id):
        self._code_task(project_id, task_id)
        run = self._code_reserve(project_id, task_id)
        try:
            result = change(self, run, "revert", {"change_id": change_id})
            return result or {"ok": False, "error": "Откат не подтверждён."}
        finally:
            self._code_release(run)
