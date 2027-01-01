import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from backend import core
from backend.services import hf_catalog

HF_DOWNLOAD_BASE = "https://huggingface.co"
DOWNLOAD_CHUNK_BYTES = 1024 * 1024


class OllamaService:
    def pull_model(self, model_id):
        if self.developer_settings.get("force_offline"):
            return {"ok": False, "error": "Включён автономный режим."}
        model_id = str(model_id or "").strip()
        if len(model_id) > 256 or not re.fullmatch(r"[A-Za-z0-9._:/-]+", model_id):
            return {"ok": False, "error": "Имя модели содержит недопустимые символы или слишком длинное."}
        with self._lock:
            if self._pull_active:
                return {"ok": False, "error": "Загрузка другой модели уже выполняется."}
            self._pull_active = True
            self._pull_model_id = model_id
            self._pull_cancel.clear()
        task_id = uuid.uuid4().hex
        try:
            threading.Thread(target=self._pull_worker, args=(task_id, model_id), daemon=True).start()
        except Exception:
            with self._lock:
                self._pull_active = False
            raise
        return {"ok": True, "task_id": task_id}

    def cancel_model_pull(self, model_id):
        with self._lock:
            if not self._pull_active or self._pull_model_id != model_id:
                return {"ok": False, "error": "Эта загрузка уже завершена."}
            self._pull_cancel.set()
            response = self._pull_response
        if response is not None:
            # Interrupt a blocked read before closing the buffered HTTP response.
            try:
                import socket
                response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass
        return {"ok": True}

    def _pull_worker(self, task_id, model_id):
        outdated = False
        try:
            if not core.is_running() and not core.start_ollama():
                raise RuntimeError("Ollama не запущена.")
            if self._pull_cancel.is_set():
                raise RuntimeError("Загрузка отменена")
            # Ollama's own hf.co pull intermittently dies with
            # "http: no Location header in response" after the whole GGUF has
            # downloaded (double redirect hf.co -> huggingface.co -> CDN).
            # Download hf.co models ourselves and create them locally instead;
            # ordinary registry models keep using /api/pull.
            if hf_catalog.parse_hf_pull_id(model_id):
                self._pull_hf_direct(model_id)
            else:
                self._pull_via_api(model_id)
            result = {"ok": True, "id": model_id, "models": self._all_models()}
        except Exception as exc:
            cancelled = self._pull_cancel.is_set()
            if not cancelled:
                core.log_error("загрузка модели", exc)
            outdated = not cancelled and core.parse_required_ollama_version(str(exc)) is not None
            result = {"ok": False, "cancelled": cancelled, "id": model_id, "error": core.friendly_error(str(exc)),
                      "models": self._all_models()}
        finally:
            with self._lock:
                self._pull_active = False
                self._pull_response = None
                self._pull_model_id = None

        self._emit("model_operation_done", result)
        if outdated:
            self._offer_ollama_update(model_id)

    def _pull_via_api(self, model_id):
        payload = json.dumps({"model": model_id, "stream": True}).encode()
        layers = {}
        meter = core.SpeedMeter()
        next_update = 0.0
        last_status = None
        success_received = False
        with core.ollama_request("/api/pull", data=payload, timeout=3600) as response:
            with self._lock:
                self._pull_response = response
            while not self._pull_cancel.is_set():
                line = response.readline(self.MAX_OLLAMA_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > self.MAX_OLLAMA_LINE_BYTES:
                    raise RuntimeError("Ollama вернула слишком большую строку данных.")
                if not line.strip():
                    continue
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise RuntimeError("Ollama вернула некорректный статус загрузки модели.")
                if data.get("error"):
                    raise RuntimeError(data["error"])
                status = data.get("status", "")
                if not isinstance(status, str):
                    raise RuntimeError("Ollama вернула некорректное состояние загрузки модели.")
                if status == "success":
                    success_received = True
                    break
                total_value = data.get("total")
                progress = None
                rate = {}
                if (isinstance(status, str) and status.startswith("pulling")
                        and type(total_value) is int and total_value > 0):
                    completed = data.get("completed", 0)
                    if type(completed) is not int or completed < 0:
                        completed = 0
                    key = str(data.get("digest") or status)
                    layers[key] = (min(completed, total_value), total_value)
                    done = sum(v[0] for v in layers.values())
                    total = sum(v[1] for v in layers.values())
                    progress = min(.99, done / total)
                    reached_end = completed >= total_value
                    now = time.monotonic()
                    if now < next_update and not reached_end:
                        continue
                    next_update = now + core.PROGRESS_INTERVAL
                    label = f"{int(progress * 100)}% · {done / 2**30:.1f} из {total / 2**30:.1f} ГБ"
                    rate = {"done": done, "total": total}
                    speed = meter.update(done, now)
                    if speed:
                        label += f" · {speed * 8 / 1e6:.0f} Мбит/с"
                        label += f" · осталось ~{core.fmt_eta((total-done)/speed)}"
                        rate.update({"speed": speed, "eta": (total-done)/speed})
                else:
                    if status == last_status:
                        continue
                    next_update = 0.0
                    label = core.STATUS_TEXT.get(status, status) if isinstance(status, str) else "Загрузка модели…"
                last_status = status
                self._emit("model_progress", {"id": model_id, "progress": progress, "text": label, **rate})
        if not success_received:
            raise RuntimeError("Поток загрузки Ollama завершился без подтверждения успеха.")

    def _ollama_blobs_dir(self):
        models_dir = os.environ.get("OLLAMA_MODELS") or os.path.join(core.HOME, "models")
        return os.path.join(models_dir, "blobs")

    def _reuse_ollama_blob(self, sha256, size, dest):
        """A finished Ollama pull may already hold this exact blob; reuse it
        instead of downloading the same gigabytes again."""
        if not sha256:
            return False
        blob = os.path.join(self._ollama_blobs_dir(), "sha256-" + sha256)
        try:
            if os.path.isfile(blob) and (not size or os.path.getsize(blob) == size):
                try:
                    os.link(blob, dest)
                except OSError:
                    shutil.copy2(blob, dest)
                return True
        except OSError:
            try:
                os.remove(dest)
            except OSError:
                pass
        return False

    def _download_hf_file(self, url, dest, expected_size, expected_sha, report):
        """Stream one HF file to dest (+ '.part' resume), reporting total bytes."""
        part = dest + ".part"
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have and expected_size and have > expected_size:
            os.remove(part)
            have = 0
        hasher = hashlib.sha256()
        if have:
            with open(part, "rb") as existing:
                for chunk in iter(lambda: existing.read(DOWNLOAD_CHUNK_BYTES), b""):
                    hasher.update(chunk)
            if expected_sha and hasher.hexdigest() == expected_sha and have == expected_size:
                os.replace(part, dest)
                report(have)
                return have
        headers = {"User-Agent": hf_catalog.USER_AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        request = urllib.request.Request(url, headers=headers)
        # urllib follows the hf.co -> huggingface.co -> CDN redirect chain
        # itself; that is exactly the step Ollama's downloader fumbles.
        with urllib.request.urlopen(request, timeout=120) as response:
            resumed = have > 0 and response.status == 206
            if not resumed:
                have = 0
                hasher = hashlib.sha256()
            mode = "ab" if resumed else "wb"
            with open(part, mode) as out:
                while True:
                    if self._pull_cancel.is_set():
                        raise RuntimeError("Загрузка отменена")
                    chunk = response.read(DOWNLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    out.write(chunk)
                    hasher.update(chunk)
                    have += len(chunk)
                    report(have)
        if expected_size and have != expected_size:
            raise RuntimeError(f"Скачанный файл повреждён: {have} из {expected_size} байт.")
        if expected_sha and hasher.hexdigest() != expected_sha:
            raise RuntimeError("Скачанный файл не совпал с контрольной суммой Hugging Face.")
        os.replace(part, dest)
        return have

    def _pull_hf_direct(self, model_id):
        repo, quant = hf_catalog.parse_hf_pull_id(model_id)
        files = hf_catalog.hf_pull_files(repo, quant)
        entries = list(files["main"]) + ([files["projector"]] if files.get("projector") else [])
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", repo.replace("/", "--")) + "-" + (quant or "auto")
        workdir = os.path.join(core.data_dir(), "model-downloads", slug)
        os.makedirs(workdir, exist_ok=True)
        total = sum(hf_catalog.sibling_size(s) for s in entries)
        state = {"done": 0, "next_update": 0.0}
        meter = core.SpeedMeter()

        def emit(force=False):
            now = time.monotonic()
            if not force and now < state["next_update"]:
                return
            state["next_update"] = now + core.PROGRESS_INTERVAL
            done, tot = state["done"], total
            progress = min(.99, done / tot) if tot else None
            label = (f"{int(progress * 100)}% · {done / 2**30:.1f} из {tot / 2**30:.1f} ГБ"
                     if tot else "Загрузка модели…")
            rate = {"done": done, "total": tot} if tot else {}
            speed = meter.update(done, now) if tot else 0
            if speed:
                label += f" · {speed * 8 / 1e6:.0f} Мбит/с"
                label += f" · осталось ~{core.fmt_eta((tot-done)/speed)}"
                rate.update({"speed": speed, "eta": (tot-done)/speed})
            self._emit("model_progress", {"id": model_id, "progress": progress, "text": label, **rate})

        downloaded = []
        try:
            for sibling in entries:
                if self._pull_cancel.is_set():
                    raise RuntimeError("Загрузка отменена")
                name = str(sibling.get("rfilename") or "")
                dest = os.path.join(workdir, os.path.basename(name))
                downloaded.append(dest)
                size = hf_catalog.sibling_size(sibling)
                sha = hf_catalog.sibling_sha256(sibling)
                if os.path.isfile(dest) and (not size or os.path.getsize(dest) == size):
                    state["done"] += size
                    emit(force=True)
                    continue
                if self._reuse_ollama_blob(sha, size, dest):
                    state["done"] += size
                    emit(force=True)
                    continue
                url = (HF_DOWNLOAD_BASE + "/" + urllib.parse.quote(repo, safe="/")
                       + "/resolve/main/" + urllib.parse.quote(name))
                base = state["done"]

                def report(done_here, base=base):
                    state["done"] = base + done_here
                    emit()

                self._download_hf_file(url, dest, size, sha, report)
                state["done"] = base + (size or os.path.getsize(dest))
                emit(force=True)

            if self._pull_cancel.is_set():
                raise RuntimeError("Загрузка отменена")
            exe = core.find_ollama()
            if not exe:
                raise RuntimeError("Ollama не найдена.")
            modelfile = os.path.join(workdir, "Modelfile")
            main_path = downloaded[0].replace("\\", "/")
            with open(modelfile, "w", encoding="utf-8") as stream:
                stream.write(f"FROM {main_path}\n")
            self._emit("model_progress", {"id": model_id, "progress": .99,
                                           "text": "Создание модели в Ollama…"})
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(core, "NO_WINDOW", 0)
            created = subprocess.run([exe, "create", model_id, "-f", modelfile],
                                     capture_output=True, text=True, timeout=3600, **kwargs)
            if created.returncode != 0:
                detail = (created.stderr or created.stdout or "").strip().splitlines()
                raise RuntimeError(detail[-1] if detail else "Ollama не смогла создать модель.")
        finally:
            # The blob now lives in Ollama's store; drop our copy (a hardlink
            # removal does not touch the stored blob). Keep partial downloads
            # for resume when creation itself failed: dest files stay only on
            # cancel/error paths handled above by not reaching this point is
            # wrong, so cleanup runs only after a successful create.
            pass
        for path in downloaded:
            try:
                os.remove(path)
            except OSError:
                pass
        for path in downloaded:
            part = path + ".part"
            if os.path.isfile(part):
                try:
                    os.remove(part)
                except OSError:
                    pass
        try:
            os.remove(modelfile)
            os.rmdir(workdir)
        except OSError:
            pass

    def delete_model(self, model_id):
        try:
            if self.developer_settings.get("force_offline"):
                raise RuntimeError("Включён автономный режим.")
            core.ollama_request("/api/delete", data=json.dumps({"model": model_id}).encode(),
                                method="DELETE", timeout=30).close()
            return {"ok": True, "models": self._all_models()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
