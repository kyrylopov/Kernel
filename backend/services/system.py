import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from backend import core

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _open_clipboard():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    for _ in range(20):
        if user32.OpenClipboard(None):
            return user32
        time.sleep(0.025)
    raise OSError(f"буфер обмена занят (ошибка {ctypes.get_last_error()})")


def clipboard_read_text():
    if os.name != "nt":
        raise OSError("буфер обмена недоступен на этой платформе")
    user32 = _open_clipboard()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    try:
        if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return ""
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            raise OSError(f"нет данных буфера обмена (ошибка {ctypes.get_last_error()})")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise OSError(f"не удалось прочитать буфер обмена (ошибка {ctypes.get_last_error()})")
        try:
            return ctypes.c_wchar_p(pointer).value or ""
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def clipboard_write_text(text):
    if os.name != "nt":
        raise OSError("буфер обмена недоступен на этой платформе")
    if not isinstance(text, str) or len(text) > 10_000_000:
        raise ValueError("неверный текст для буфера обмена")
    user32 = _open_clipboard()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
    kernel32.GlobalFree.restype = wintypes.HANDLE
    try:
        if not user32.EmptyClipboard():
            raise OSError(f"не удалось очистить буфер обмена (ошибка {ctypes.get_last_error()})")
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not handle:
            raise OSError(f"не удалось выделить память (ошибка {ctypes.get_last_error()})")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            raise OSError(f"не удалось записать буфер обмена (ошибка {ctypes.get_last_error()})")
        try:
            ctypes.memmove(pointer, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            raise OSError(f"не удалось записать буфер обмена (ошибка {ctypes.get_last_error()})")
        # The clipboard owns the handle now; do not free it.
    finally:
        user32.CloseClipboard()


class System:
    def check_updates(self):
        try:
            result = core.check_for_update()
            return {"ok": True, "update": result}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def clipboard_read_text(self):
        try:
            return {"ok": True, "text": clipboard_read_text()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def clipboard_write_text(self, text):
        try:
            clipboard_write_text(text)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_ollama_download_page(self):
        try:
            if os.name == "nt":
                os.startfile("https://ollama.com/download")
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "https://ollama.com/download"])
            else:
                subprocess.Popen(["xdg-open", "https://ollama.com/download"])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_log(self):
        path = os.path.join(core.log_dir(), "app.log")
        try:
            with open(path, encoding="utf-8") as file:
                return {"ok": True, "text": core.redact_secrets(file.read())}
        except OSError:
            return {"ok": True, "text": "Журнал пока пуст."}

    def open_log_folder(self):
        path = core.log_dir()
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def install_ollama(self):
        with self._lock:
            if self._ollama_install_task:
                return {"ok": True, "task_id": self._ollama_install_task, "already_running": True}
            task_id = uuid.uuid4().hex
            self._ollama_install_task = task_id
        try:
            threading.Thread(target=self._install_ollama_worker, args=(task_id,), daemon=True).start()
        except Exception:
            with self._lock:
                self._ollama_install_task = None
            raise
        return {"ok": True, "task_id": task_id}

    def _install_ollama_worker(self, task_id):
        try:
            folder = os.path.join(core.data_dir(), "downloads")
            os.makedirs(folder, exist_ok=True)
            self._emit("setup_status", {"text": "Проверяю версию Ollama…"})
            zip_url, expected_sha, tag = core.resolve_ollama_standalone()
            path = os.path.join(folder, core.OLLAMA_STANDALONE_ASSET)
            meter = core.SpeedMeter()

            def report(done, total):
                event = {"progress": done / total if total else 0,
                         "done": done, "total": total}
                speed = meter.update(done)
                if speed:
                    event["speed"] = speed
                    if total > done:
                        event["eta"] = (total - done) / speed
                self._emit("setup_progress", event)

            self._emit("setup_status", {"text": "Скачиваю Ollama без окна и трея…"})
            core.download_to(zip_url, path, report,
                max_bytes=core.OLLAMA_STANDALONE_MAX_BYTES)
            self._emit("setup_status", {"text": "Проверяю целостность Ollama…"})
            core.verify_sha256(path, expected_sha)
            self._emit("setup_status", {"text": "Устанавливаю Ollama…"})
            staging = os.path.join(folder, "ollama-stage")
            target = core.ollama_standalone_dir()
            shutil.rmtree(staging, ignore_errors=True)
            try:
                core.safe_extract_zip(path, staging,
                    max_bytes=core.OLLAMA_EXTRACT_MAX_BYTES)
                if not os.path.isfile(os.path.join(staging, "ollama.exe")):
                    raise RuntimeError("в архиве Ollama нет программы ollama.exe")
                core.disable_ollama_tray()
                shutil.rmtree(target, ignore_errors=True)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                os.replace(staging, target)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
            try:
                os.remove(path)
            except OSError:
                pass
            if not core.find_ollama():
                raise RuntimeError("Ollama не найдена после распаковки.")
            self._emit("setup_status", {"text": "Запускаю Ollama…"})
            running = bool(core.is_running()) or bool(core.start_ollama())
            self._emit("setup_done", {
                "ok": True, "installed": True, "running": running, "version": tag
            })
        except Exception as exc:
            core.log_error("установка Ollama", exc)
            self._emit("setup_done", {"ok": False, "error": str(exc)})
        finally:
            with self._lock:
                self._ollama_install_task = None

    # ----- Ollama update: the program may look for a new version, only the user starts the download -----

    def _ollama_autoupdate_enabled(self):
        """May the program look for a new version by itself? (the setting kept its first name)"""
        return self.settings.get("ollama_autoupdate", True) is not False

    def _ollama_current_version(self):
        return core.installed_ollama_version()

    def get_ollama_info(self):
        try:
            exe = core.find_ollama()
            return {"ok": True, "installed": bool(exe), "managed": bool(exe) and core.is_managed_ollama(),
                    "running": bool(core.is_running()),
                    "version": self._ollama_current_version() if exe else None,
                    "autoupdate": self._ollama_autoupdate_enabled(),
                    "last_checked": self.settings.get("ollama_last_update_check")}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _record_ollama_check(self):
        try:
            with self._lock:
                self.settings["ollama_last_update_check"] = int(time.time())
                core.save_settings(self.settings)
        except Exception as exc:
            core.log_error("сохранение времени проверки Ollama", exc)

    def _ollama_busy(self):
        if getattr(self, "_pull_active", False):
            return True
        if getattr(self, "_ollama_install_task", None):
            return True
        if getattr(self, "_tasks", None):
            return True
        if getattr(self, "_code_runs", None):
            return True
        return False

    def _find_ollama_update(self):
        """Compare the installed Ollama with the latest release; update_ollama() takes what was found here."""
        managed = core.is_managed_ollama()
        release = core.resolve_ollama_standalone_full() if managed else core.resolve_ollama_setup_full()
        self._record_ollama_check()
        current = self._ollama_current_version()
        latest = release["tag"].lstrip("vV")
        comparison = core.ollama_version_compare(latest, current or "")
        self._ollama_release = {**release, "version": latest, "managed": managed}
        return {"version": current, "latest": latest, "size": int(release.get("size") or 0),
                "managed": managed, "update_available": comparison is None or comparison > 0}

    def check_ollama_update(self):
        """The button in the settings: says what is available and changes nothing."""
        if self.developer_settings.get("force_offline"):
            return {"ok": False, "error": "Включён автономный режим разработчика."}
        if not core.find_ollama():
            return {"ok": False, "error": "Ollama не установлена. Установите её на странице «Модели»."}
        if self._ollama_update_task:
            return {"ok": True, "busy": True}
        try:
            return {"ok": True, **self._find_ollama_update()}
        except Exception as exc:
            core.log_error("проверка обновления Ollama", exc)
            return {"ok": False, "error": f"Не удалось проверить обновление Ollama: {exc}"}

    def _offer_ollama_update(self, model=None):
        """Look for a new version in the background. If there is one, the interface asks the user;
        model is the one that could not be downloaded with the installed version."""
        if (self.developer_settings.get("force_offline") or not self._ollama_autoupdate_enabled()
                or self._ollama_update_task or not core.find_ollama()):
            return

        def check():
            try:
                found = self._find_ollama_update()
                if found["update_available"]:
                    self._emit("ollama_update_available", {**found, "model": model})
            except Exception as exc:
                core.log_error("проверка обновления Ollama", exc)

        threading.Thread(target=check, daemon=True).start()

    def _schedule_ollama_update_check(self):
        """Started from bootstrap; looks for a new version at most once a day."""
        last = self.settings.get("ollama_last_update_check")
        if type(last) not in (int, float) or time.time() - last >= 86400:
            self._offer_ollama_update()

    def update_ollama(self, version):
        """Download and install the version that the user was shown and agreed to."""
        release = self._ollama_release
        if not release or release["version"] != version:
            return {"ok": False, "error": "Проверьте обновление Ollama ещё раз."}
        with self._lock:
            if self._ollama_update_task:
                return {"ok": False, "error": "Обновление Ollama уже выполняется."}
            self._ollama_update_task = version
        try:
            threading.Thread(target=self._ollama_update_worker, args=(release,), daemon=True).start()
        except Exception:
            with self._lock:
                self._ollama_update_task = None
            raise
        return {"ok": True}

    def _ollama_update_worker(self, release):
        try:
            folder = os.path.join(core.data_dir(), "downloads")
            os.makedirs(folder, exist_ok=True)
            managed, latest = release["managed"], release["version"]
            current = self._ollama_current_version()
            comparison = core.ollama_version_compare(latest, current or "")
            if comparison is not None and comparison <= 0:
                self._emit("setup_done", {"ok": True, "updated": False,
                                          "version": current, "latest": latest})
                return
            size = int(release.get("size") or 0)
            if size:
                free = shutil.disk_usage(folder).free
                needed = size + 2 * 1024**3
                if free < needed:
                    raise RuntimeError(
                        f"Не хватает места на диске для обновления Ollama: нужно около "
                        f"{size / 2**30:.1f} ГБ плюс запас, свободно {free / 2**30:.1f} ГБ.")
            path = os.path.join(folder, (core.OLLAMA_STANDALONE_ASSET if managed
                                         else core.OLLAMA_SETUP_ASSET) + ".update")
            meter = core.SpeedMeter()

            def report(done, total):
                event = {"progress": done / total if total else 0,
                         "done": done, "total": total}
                speed = meter.update(done)
                if speed:
                    event["speed"] = speed
                    if total > done:
                        event["eta"] = (total - done) / speed
                self._emit("setup_progress", event)

            self._emit("setup_status", {"text": "Скачиваю обновление Ollama…"})
            core.download_to(release["url"], path, report,
                max_bytes=core.OLLAMA_STANDALONE_MAX_BYTES)
            self._emit("setup_status", {"text": "Проверяю целостность Ollama…"})
            core.verify_sha256(path, release["sha256"])
            if not managed:
                core.verify_ollama_installer(path)
            staging = None
            if managed:
                staging = os.path.join(folder, "ollama-update-stage")
                shutil.rmtree(staging, ignore_errors=True)
                try:
                    core.safe_extract_zip(path, staging,
                        max_bytes=core.OLLAMA_EXTRACT_MAX_BYTES)
                    if not os.path.isfile(os.path.join(staging, "ollama.exe")):
                        raise RuntimeError("в архиве Ollama нет программы ollama.exe")
                except Exception:
                    shutil.rmtree(staging, ignore_errors=True)
                    raise
            waited = 0
            warned = False
            while self._ollama_busy() and waited < 1800:
                if not warned:
                    self._emit("setup_status", {"text": "Жду завершения текущих задач…"})
                    warned = True
                time.sleep(2)
                waited += 2
            if self._ollama_busy():
                if staging:
                    shutil.rmtree(staging, ignore_errors=True)
                raise RuntimeError("Не удалось дождаться завершения текущих задач; обновление отложено, старая версия сохранена.")
            self._emit("setup_status", {"text": "Устанавливаю обновление Ollama…"})
            if managed:
                core.stop_managed_ollama()

                def verify():
                    if not core.start_ollama():
                        return False
                    version = core.server_ollama_version()
                    compared = core.ollama_version_compare(version or "", latest)
                    return compared is not None and compared >= 0

                replaced = core.replace_ollama(staging, core.ollama_standalone_dir(), verify)
                try:
                    os.remove(path)
                except OSError:
                    pass
                if not replaced:
                    core.start_ollama()
                    raise RuntimeError("Новая версия Ollama не запустилась, восстановлена прежняя версия.")
            else:
                system_exe = core.find_ollama()
                core.stop_managed_ollama()
                if system_exe:
                    core.stop_system_ollama_servers(system_exe)
                for _ in range(20):
                    if not core.is_running():
                        break
                    time.sleep(0.5)
                install_started = time.time()
                core.run_ollama_setup(path)
                # The installer starts the desktop app from its [Run] entry
                # (nowait, no skipifsilent), possibly after setup itself
                # exits. Wait for that exact process and close only it; the
                # user's autostart entry stays untouched. Then serve hidden.
                if system_exe:
                    app_exe = os.path.join(os.path.dirname(system_exe), core.OLLAMA_TRAY_EXE)
                    core.wait_and_close_ollama_app(app_exe, install_started - 2)
                try:
                    os.remove(path)
                except OSError:
                    pass
                started = core.start_ollama()
                version = core.server_ollama_version() if started else None
                compared = core.ollama_version_compare(version or "", latest)
                if not started or compared is None or compared < 0:
                    raise RuntimeError(
                        "Ollama установилась, но новая версия не запустилась "
                        f"(сервер отвечает: {version or 'нет ответа'}). "
                        "Скачайте Ollama вручную кнопкой ниже или с сайта ollama.com.")
            self._emit("setup_done", {"ok": True, "updated": True, "installed": True,
                                      "running": True, "version": latest})
        except Exception as exc:
            core.log_error("обновление Ollama", exc)
            self._emit("setup_done", {"ok": False, "error": str(exc) or "Не удалось обновить Ollama."})
        finally:
            with self._lock:
                self._ollama_update_task = None

    def close(self):
        """Finish the work: called by the window event and once more before the program exits."""
        with self._close_lock:
            if self._closed:
                return True
            self._closed = True
            self._finish_chat(5)
            self._shutdown_code()
            self._wallpaper_session.close()
            if self.settings.get("keep_alive") == "Пока открыта программа":
                # The program is about to exit and would take the thread with it: wait, but not forever.
                unloading = threading.Thread(target=core.unload_all, daemon=True)
                unloading.start()
                unloading.join(5)
            return True
