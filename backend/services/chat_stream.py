"""Streaming, request budgeting and compatibility with local Ollama models."""
import io
import json
import re
import time
import urllib.error

from backend import core

_THINK_DEFAULT = object()
_NO_RETRY = object()
_THINK_ORDER = ("low", "medium", "high", "xhigh", "max")
MAX_HTTP_ERROR_BODY = 800
MAX_HTTP_ERROR_DETAIL = 400


def _read_http_error_body(exc, limit=MAX_HTTP_ERROR_BODY):
    """Read at most `limit` characters from an HTTPError body; never raise."""
    try:
        raw = exc.read(limit + 1)
    except Exception:
        return ""
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    else:
        text = str(raw or "")
    return text[:limit]


def _clean_http_error_detail(text):
    """Make an Ollama error safe to show: no secrets, control codes or paths."""
    value = str(text or "")
    if not value.strip():
        return ""
    try:
        data = json.loads(value)
    except Exception:
        data = None
    if isinstance(data, dict):
        for key in ("error", "message"):
            if data.get(key) is not None:
                value = str(data[key])
                break
        else:
            value = json.dumps(data, ensure_ascii=False)
    elif isinstance(data, str):
        value = data
    value = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", value)
    value = "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in value)
    value = core.redact_secrets(value)
    value = re.sub(r"\s+", " ", value).strip()
    # Never leak a local path. The greedy drive-letter rule also removes the
    # rest of that line, which is safer than leaving a partial path behind.
    value = re.sub(r"(?i)(?:file:///)?[A-Z]:[/\\][^\r\n\"'<>|]*", "<путь>", value)
    value = re.sub(r"\S*\\\S*", "<путь>", value)
    if len(value) > MAX_HTTP_ERROR_DETAIL:
        value = value[:MAX_HTTP_ERROR_DETAIL].rstrip() + " …"
    return value


def _ollama_http_error(exc, body_text=None):
    """Turn an HTTPError into a concise RuntimeError with Ollama's own detail."""
    text = _read_http_error_body(exc) if body_text is None else body_text
    detail = _clean_http_error_detail(text)
    if exc.code == 500:
        message = "Ollama вернула внутреннюю ошибку сервера"
    else:
        message = f"Ollama вернула ошибку {exc.code}"
    if detail:
        message += ". Подробности: " + detail
    elif exc.code == 500:
        message += " (HTTP 500)."
    elif getattr(exc, "reason", None):
        message += f" ({exc.reason})."
    else:
        message += "."
    return RuntimeError(message)


class AnswerInterrupted(RuntimeError):
    """The stream broke after a part of the answer had already arrived."""

    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


class ThinkFilter:
    """Stateful streaming filter for <think> blocks embedded in content.

    The filter keeps its state between chunks, so tags split across chunks are
    handled correctly. Fenced code blocks and inline code are literal text.
    A model may also just mention the tag, and the rest of its answer must stay:
    - a tag that is never closed is plain text, like everything after it;
    - inside an answer, a tag followed by a space or punctuation is plain text.
    splitThinkingContent in frontend/src/thinking.ts applies the same rules;
    tests/think_cases.json checks both.
    """
    _OPEN_TAGS = ("<think>", "<thinking>")
    _CLOSE_TAGS = ("</think>", "</thinking>")

    def __init__(self):
        self._pending = ""
        self._tag = None    # the open tag of the current block and the text after it
        self._block = []
        self._started = False    # some visible text was returned
        self._fence = False
        self._inline_code = False
        self.saw_thinking = False
        self.mistaken_thinking = ""    # returned as thinking, but the first tag was never closed
        self._captured_thinking = []

    def feed_split(self, chunk):
        """Return (visible_text, thinking_text) for a streamed chunk."""
        self._captured_thinking = []
        visible = self.feed(chunk)
        thinking = "".join(self._captured_thinking)
        self._captured_thinking = []
        return visible, thinking

    def flush_split(self, complete=True):
        """Flush buffered text and return (visible_text, thinking_text)."""
        self._captured_thinking = []
        visible = self.flush(complete)
        thinking = "".join(self._captured_thinking)
        self._captured_thinking = []
        return visible, thinking

    @staticmethod
    def _match(text, tags):
        low = text.lower()
        for tag in tags:
            if low.startswith(tag):
                return tag
        return None

    @staticmethod
    def _could_be(text, tags):
        low = text.lower()
        return any(tag.startswith(low) for tag in tags)

    def feed(self, chunk):
        self._pending += str(chunk or "")
        out = []
        while self._pending:
            if self._tag is not None:
                if self._step_thinking():
                    break
            else:
                if self._step_normal(out):
                    break
                self._started = self._started or bool(out and out[-1].strip())
        return "".join(out)

    def flush(self, complete=True):
        """Return the held text. An answer that was cut inside its first block has only thinking."""
        text, self._pending = self._pending, ""
        if self._tag is None:
            return text
        tag, self._tag = self._tag, None
        if not self._started:
            if not complete:
                self._captured_thinking.append(text)
                return ""
            self.mistaken_thinking = "".join(self._block)
        return tag + "".join(self._block) + text

    def _step_normal(self, out):
        text = self._pending
        indexes = [index for index in (text.find("<"), text.find("`")) if index != -1]
        if not indexes:
            out.append(text)
            self._pending = ""
            return False
        index = min(indexes)
        if index:
            out.append(text[:index])
            self._pending = text[index:]
            return False
        if text.startswith("<"):
            tag = self._match(text, self._OPEN_TAGS)
            if tag is not None:
                after = text[len(tag):len(tag) + 1]
                literal = self._fence or self._inline_code
                if self._started and not literal:
                    if not after:
                        return True
                    literal = not (after.isalnum() or after in "\r\n")
                if literal:
                    out.append(text[:len(tag)])
                else:
                    self._tag, self._block = text[:len(tag)], []
                    self.saw_thinking = True
                self._pending = text[len(tag):]
                return False
            if self._could_be(text, self._OPEN_TAGS):
                return True
            out.append("<")
            self._pending = text[1:]
            return False
        run = len(text) - len(text.lstrip("`"))
        if run == len(text) and run < 3:
            return True
        if run >= 3:
            self._fence = not self._fence
            out.append(text[:3])
            self._pending = text[3:]
            return False
        if self._fence:
            out.append(text[:run])
        else:
            self._inline_code = not self._inline_code
            out.append(text[:run])
        self._pending = text[run:]
        return False

    def _step_thinking(self):
        text = self._pending
        index = text.find("<")
        if index == 0:
            tag = self._match(text, self._CLOSE_TAGS)
            if tag is not None:
                if self._started:
                    self._captured_thinking.extend(self._block)
                self._pending = text[len(tag):]
                self._tag = None
                return False
            if self._could_be(text, self._CLOSE_TAGS):
                return True
            index = 1
        elif index == -1:
            index = len(text)
        self._block.append(text[:index])
        if not self._started:    # inside an answer the block is held until it is closed
            self._captured_thinking.append(text[:index])
        self._pending = text[index:]
        return False


class ChatStream:
    @staticmethod
    def _strip_think_tags(text):
        """Remove model 'thinking' blocks from a complete text (non-streaming helper)."""
        if not text:
            return text
        think_filter = ThinkFilter()
        return think_filter.feed(text) + think_filter.flush()

    @staticmethod
    def _generation_status(done_reason, eval_count, num_predict, char_limit_hit=False):
        """Return (truncated, reason) without treating a missing done_reason as proof."""
        if char_limit_hit:
            return True, "char_limit"
        if done_reason == "length":
            return True, "num_predict"
        if done_reason:
            return False, None
        if (isinstance(eval_count, int) and isinstance(num_predict, int)
                and num_predict > 0 and eval_count >= num_predict):
            return True, "num_predict_evidence"
        return False, None

    @staticmethod
    def _cheaper_think_value(current, options):
        """Pick one cheaper value that this exact model declares, or _NO_RETRY."""
        values = (options or {}).get("values") or []
        if current is False or not values:
            return _NO_RETRY
        if False in values:
            return False
        strings = [value for value in values if isinstance(value, str)]
        known = [value for value in strings if value in _THINK_ORDER]
        if not known:
            return _NO_RETRY
        current_rank = _THINK_ORDER.index(current) if current in _THINK_ORDER else len(_THINK_ORDER)
        cheaper = [value for value in known if _THINK_ORDER.index(value) < current_rank]
        if cheaper:
            return min(cheaper, key=_THINK_ORDER.index)
        if current not in _THINK_ORDER:
            return min(known, key=_THINK_ORDER.index)
        return _NO_RETRY

    def _chat_body(self, model, messages, extra=None, think=_THINK_DEFAULT, meta=None, generation_options=None):
        settings = {**self.settings, **(generation_options or {})}
        show_thinking = bool(settings.get("show_thinking"))
        custom_prompt = str(settings.get("system_prompt") or "").strip()
        if custom_prompt:
            sys_content = custom_prompt
        else:
            sys_content = (
                "Отвечай сразу по существу, без вступлений вроде "
                "«Хорошо, я буду отвечать на русском». "
                "Пиши на том же языке, на котором написан запрос пользователя."
            )
            if not show_thinking:
                sys_content += " Не раскрывай цепочку рассуждений и не используй теги <think>."
        sys_msg = {"role": "system", "content": sys_content}
        if not messages or messages[0].get("role") != "system":
            messages = [sys_msg] + list(messages)
        try:
            num_predict = int(settings.get("num_predict") or 4096)
        except (TypeError, ValueError):
            num_predict = 4096
        num_predict = max(256, min(65536, num_predict))
        selected_context = settings.get("num_ctx_label", "Авто (по умолчанию)")
        context_mode = core.normalize_context_mode(settings.get("context_mode"), selected_context)
        costs = [core.estimate_tokens_text(message.get("content") or "")
                 + 800 * len(message.get("images") or [])
                 for message in messages]
        prompt_tokens = sum(costs)
        if context_mode == "manual":
            context_limit = core.CTX_OPTIONS.get(selected_context, 0) or 32768
            context_limit = min(context_limit, core.CONTEXT_MAX)
        elif context_mode == "max":
            advertised = core.model_context_limit(model)
            if not advertised:
                raise RuntimeError(
                    "Не удалось определить максимум контекста модели. "
                    "Выберите «Авто» или число в настройке «Длина контекста».")
            context_limit = min(advertised, core.CONTEXT_MAX)
        else:
            context_limit, required = core.auto_context_limit(prompt_tokens, num_predict)
            if required > context_limit:
                raise RuntimeError(
                    "Сообщение слишком большое для автоматического лимита 1 048 576 токенов. "
                    "Разделите файл или выберите меньше текста."
                )
        # The instructions and the actual user turn must fit even in a small manual context.
        num_predict = core.answer_token_limit(context_limit, num_predict, prompt_tokens, costs[0] + costs[-1])
        stats = {}
        messages = self._trim_context_history(
            messages, context_limit, reserve=num_predict + 1024, stats=stats)
        body = {
            "model": model,
            "messages": messages,
            "stream": True,
            "keep_alive": core.KEEP_ALIVE_OPTIONS.get(settings.get("keep_alive"), "15m"),
        }
        think_value = show_thinking if think is _THINK_DEFAULT else think
        if think_value is not None:
            # Ollama's system prompt alone cannot disable reasoning on models such
            # as Qwen3/Qwen4, so the level is sent in the API request as well.
            body["think"] = think_value
        options = {}
        options["num_ctx"] = context_limit
        temp = core.CREATIVITY.get(
            settings.get("creativity", "Сбалансированно")
        )
        if temp is not None:
            options["temperature"] = temp
        options["num_predict"] = num_predict
        if extra:
            options.update(extra)
        if options:
            body["options"] = options
        if meta is not None:
            meta.update({
                "context_limit": context_limit,
                "num_predict": num_predict,
                "context_mode": context_mode,
                "history_trimmed": bool(stats.get("trimmed")),
                "history_dropped": int(stats.get("dropped") or 0),
            })
        return body

    def _open_chat_stream(self, body, task_id=None, stop_event=None):
        """Open the streaming request, degrading an unsupported think value.

        The socket is registered in _task_responses as soon as it connects,
        so stopping works while Ollama is still reading the prompt.
        """
        while True:
            try:
                return core.open_ollama_stream(
                    "/api/chat", json.dumps(body).encode("utf-8"),
                    should_stop=stop_event.is_set if stop_event is not None else None,
                    register=(lambda sock: self._task_responses.__setitem__(task_id, sock))
                    if task_id else None)
            except InterruptedError:
                if stop_event is None or not stop_event.is_set():
                    raise
                # Stopped while Ollama was still reading the prompt: hand back
                # an empty stream so the caller finishes as a clean stop.
                return io.BytesIO(b"")
            except urllib.error.HTTPError as exc:
                text = _read_http_error_body(exc)
                if exc.code == 400 and "think" in text.lower() and "think" in body:
                    if isinstance(body.get("think"), str):
                        # Older Ollama knows only the boolean form.
                        body["think"] = body["think"] != "low"
                    elif body.get("think") is True:
                        # The model rejects thinking altogether; explicit
                        # False is accepted and stops templates that reason
                        # by default (dropping the key would keep their
                        # built-in maximum effort and burn the limit).
                        body["think"] = False
                    else:
                        body.pop("think", None)
                    continue
                raise _ollama_http_error(exc, text) from exc

    def _trim_context_history(self, messages, context_limit, reserve=4096, stats=None):
        """Keep recent turns within the context limit chosen for this request."""
        budget = max(1024, context_limit - max(0, int(reserve)))
        system_messages = [message for message in messages if message.get("role") == "system"]
        conversation_messages = [message for message in messages if message.get("role") != "system"]
        result = []
        used = sum(core.estimate_tokens_text(message.get("content") or "") for message in system_messages)
        image_bytes = 0
        if used >= budget:
            raise RuntimeError("Системная инструкция превышает выбранный размер контекста.")
        for message in reversed(conversation_messages):
            cost = core.estimate_tokens_text(message.get("content") or "")
            cost += 800 * len(message.get("images") or [])
            message_image_bytes = sum(len(image) * 3 // 4 for image in (message.get("images") or []))
            if result and image_bytes + message_image_bytes > self.MAX_CONTEXT_IMAGE_BYTES:
                break
            if used + cost > budget:
                if not result:
                    raise RuntimeError(
                        f"Последнее сообщение требует примерно {cost:,} токенов, "
                        f"а выбранный лимит оставляет {budget:,} токенов для текста. "
                        "Выберите «Авто» или увеличьте контекст в настройках."
                    )
                break
            result.append(message)
            used += cost
            image_bytes += message_image_bytes
        if stats is not None:
            stats["trimmed"] = len(result) < len(conversation_messages)
            stats["dropped"] = len(conversation_messages) - len(result)
        return system_messages + list(reversed(result))

    def _stream_chat_once(self, body, task_id, stop_event, show_thinking):
        """Read one Ollama stream, keeping visible content separate from thinking."""
        visible_answer = ""
        thinking_text = ""
        thinking_seen = False
        thinking_started_at = None
        thinking_ended_at = None
        done_received = False
        done_reason = None
        eval_count = None
        prompt_eval_count = None
        eval_duration = None
        char_limit_hit = False
        failure = None
        think_sent = body.get("think")
        splitter = ThinkFilter()

        def record_thinking(piece):
            nonlocal thinking_seen, thinking_text, thinking_started_at
            if not piece:
                return
            thinking_seen = True
            if thinking_started_at is None:
                thinking_started_at = time.monotonic()
            if show_thinking:
                remaining = self.MAX_GENERATED_CHARS - len(thinking_text)
                if remaining > 0:
                    emit_piece = piece[:remaining]
                    thinking_text += emit_piece
                    self._emit("chat_chunk", {
                        "task_id": task_id,
                        "text": "",
                        "thinking": emit_piece,
                    })
            else:
                now = time.time()
                last = getattr(self, "_last_think_emit", 0)
                if now - last >= 0.8:
                    self._last_think_emit = now
                    self._emit("chat_stage", {"task_id": task_id, "stage": "Думаю"})

        def record_visible(piece):
            nonlocal visible_answer, thinking_ended_at, char_limit_hit
            if not piece:
                return False
            if not visible_answer and thinking_seen:
                piece = piece.lstrip()
                if not piece:
                    return False
            if thinking_started_at is not None and thinking_ended_at is None:
                thinking_ended_at = time.monotonic()
            remaining = self.MAX_GENERATED_CHARS - len(visible_answer)
            if remaining <= 0:
                char_limit_hit = True
                return True
            if len(piece) > remaining:
                piece = piece[:remaining]
                char_limit_hit = True
                visible_answer += piece
                self._emit("chat_chunk", {"task_id": task_id, "text": piece})
                return True
            visible_answer += piece
            self._emit("chat_chunk", {"task_id": task_id, "text": piece})
            return False

        with self._open_chat_stream(body, task_id, stop_event) as response:
            think_sent = body.get("think")
            try:
                while True:
                    if stop_event.is_set():
                        break
                    line = response.readline(self.MAX_OLLAMA_LINE_BYTES + 1)
                    if not line:
                        break
                    if len(line) > self.MAX_OLLAMA_LINE_BYTES:
                        raise RuntimeError("Ollama вернула слишком большую строку данных.")
                    if stop_event.is_set():
                        break
                    if not line.strip():
                        continue
                    try:
                        data = json.loads(line)
                    except Exception as exc:
                        # One malformed line must not crash the generation
                        # and lose the answer streamed so far.
                        core.log_error("некорректная строка потока Ollama", exc)
                        continue
                    if not isinstance(data, dict):
                        continue
                    if data.get("error"):
                        raise RuntimeError(data["error"])
                    message = data.get("message") or {}
                    think_chunk = message.get("thinking") or ""
                    if think_chunk:
                        record_thinking(think_chunk)
                    chunk = message.get("content") or ""
                    if chunk:
                        visible_chunk, tag_thinking = splitter.feed_split(chunk)
                        if tag_thinking:
                            record_thinking(tag_thinking)
                        if visible_chunk and record_visible(visible_chunk):
                            break
                    if data.get("done") is True:
                        done_received = True
                        done_reason = data.get("done_reason")
                        eval_count = data.get("eval_count")
                        prompt_eval_count = data.get("prompt_eval_count")
                        eval_duration = data.get("eval_duration")
                        break
            except Exception as exc:
                if not stop_event.is_set():
                    failure = exc
            finally:
                with self._lock:
                    self._task_responses.pop(task_id, None)
        if failure is None and not done_received and not char_limit_hit and not stop_event.is_set():
            failure = RuntimeError(
                "Поток Ollama завершился до получения признака done. Ответ не сохранён как завершённый.")

        truncated, _ = self._generation_status(
            done_reason, eval_count, (body.get("options") or {}).get("num_predict"), char_limit_hit)
        visible_tail, thinking_tail = splitter.flush_split(done_received and not truncated)
        if thinking_tail:
            record_thinking(thinking_tail)
        if splitter.mistaken_thinking:
            thinking_text = thinking_text.removesuffix(splitter.mistaken_thinking)
            self._emit("chat_stage", {"task_id": task_id, "stage": "Думаю", "reset_answer": True})
        if visible_tail:
            record_visible(visible_tail)
        if thinking_started_at is not None and thinking_ended_at is None:
            thinking_ended_at = time.monotonic()
        thinking_elapsed = (
            round(max(0.0, thinking_ended_at - thinking_started_at), 2)
            if thinking_started_at is not None and show_thinking and thinking_text
            else None
        )
        thinking_seen = thinking_seen or splitter.saw_thinking
        speed = eval_count / (eval_duration / 1e9) if eval_count and eval_duration else None
        reported = ((prompt_eval_count or 0) + (eval_count or 0)) if done_received else None
        result = {
            "answer": visible_answer, "visible_answer": visible_answer,
            "thinking": thinking_text if show_thinking else "",
            "thinking_elapsed": thinking_elapsed,
            "thinking_seen": thinking_seen, "done_reason": done_reason,
            "eval_count": eval_count, "prompt_eval_count": prompt_eval_count,
            "speed": speed, "reported": reported,
            "char_limit_hit": char_limit_hit, "think_sent": think_sent,
        }
        if failure is not None:
            if visible_answer.strip():
                raise AnswerInterrupted(str(failure), result) from failure
            raise failure
        return result

    def _empty_answer_message(self, result, truncated, reason, retried):
        thinking = bool(result.get("thinking_seen"))
        if reason == "char_limit":
            text = "Ollama завершила запрос: ответ достиг внутреннего лимита длины приложения."
        elif truncated and thinking:
            text = "Ollama завершила запрос без видимого ответа: модель израсходовала лимит ответа на скрытые рассуждения."
        elif thinking:
            text = "Ollama завершила запрос без видимого ответа: модель вернула только скрытые рассуждения."
        else:
            text = "Ollama завершила запрос без ответа: модель не прислала текст."
        if retried:
            text += " Повторная попытка с более экономным режимом мышления тоже не дала ответа."
        elif truncated and thinking:
            text += " Более экономный режим мышления для этой модели недоступен."
        if thinking:
            text += " Снизьте уровень мышления в настройках или выберите другую модель."
        else:
            text += " Повторите запрос или выберите другую модель."
        return text

    def _log_empty_answer(self, model, result, reason, retried, num_predict):
        try:
            core.LOG.error(
                "empty model answer: model=%s done_reason=%s eval_count=%s num_predict=%s "
                "prompt_eval_count=%s think_sent=%r retried=%s thinking_seen=%s truncation=%s",
                core.redact_secrets(model), result.get("done_reason"), result.get("eval_count"), num_predict,
                result.get("prompt_eval_count"), result.get("think_sent"), retried,
                result.get("thinking_seen"), reason)
        except Exception:
            pass


    def _generate_chat(self, task_id, stop_event, model, history, settings, retry, meta, replacing=False):
        messages = self._plain_history(history)
        for message in messages:
            if message["role"] == "assistant":
                message["content"] = self._strip_think_tags(message["content"])
        style, custom = retry
        hint = core.REGEN_TEXT.get(style, custom)
        if hint and messages:
            messages[-1]["content"] += "\n\n" + hint
        extra = {"temperature": core.REGEN_TEMP[style]} if style in core.REGEN_TEMP else {}
        capabilities = core.model_capabilities(model)
        thinking_options = core.model_thinking_options(model)
        think = core.resolve_think_value(
            model, settings, options=thinking_options, capabilities=capabilities)
        if think is None and core.model_template_supports_reasoning(model):
            # Ollama declares no thinking values for this family, so no level
            # can be sent -- but the template still reasons at its built-in
            # maximum effort and eats the whole answer limit. Explicitly
            # disabling thinking is the only controllable setting here.
            think = False
        body = self._chat_body(model, messages, extra, think, meta, settings)
        base_num_predict = meta["num_predict"]
        show_thinking = settings.get("show_thinking") is True
        attempt = 0
        continues = 0
        continued_answer = ""
        while True:
            if stop_event.is_set():
                return "", None, None
            try:
                result = self._stream_chat_once(body, task_id, stop_event, show_thinking)
            except AnswerInterrupted as exc:
                if replacing:
                    raise  # a broken retry/edit must not replace the previous branch
                core.log_error("ответ модели прервался", exc)
                result, truncated, reason = exc.result, True, "interrupted"
                break
            truncated, reason = self._generation_status(
                result["done_reason"], result["eval_count"], meta["num_predict"], result["char_limit_hit"])
            if (result["visible_answer"].strip() and not stop_event.is_set() and truncated
                    and reason in ("num_predict", "num_predict_evidence") and continues < 3):
                # The answer hit the token limit mid-text: continue it from
                # the cutoff instead of handing back a truncated reply.
                # Continuation runs without new reasoning and with a doubled
                # limit (x2, x4, x8), so it does not burn the budget again.
                continues += 1
                continued_answer += result["answer"]
                self._emit("chat_stage", {"task_id": task_id,
                                          "stage": "Продолжаю ответ…"})
                bigger = min(65536, base_num_predict * (2 ** continues))
                body = self._chat_body(
                    model,
                    messages + [
                        {"role": "assistant", "content": continued_answer},
                        {"role": "user", "content": (
                            "Продолжи ответ ровно с места, где он оборвался. "
                            "Не повторяй уже написанное и не добавляй вступлений — "
                            "просто продолжи текст с оборванной фразы.")},
                    ],
                    extra, False, meta, {**settings, "num_predict": bigger})
                continue
            if result["visible_answer"].strip() or stop_event.is_set():
                break
            if (attempt < 2 and result["thinking_seen"] and truncated
                    and reason in ("num_predict", "num_predict_evidence")):
                cheaper = (self._cheaper_think_value(result["think_sent"], thinking_options)
                           if not attempt else _NO_RETRY)
                if cheaper is not _NO_RETRY:
                    attempt += 1
                    self._emit("chat_stage", {"task_id": task_id, "reset_answer": True,
                                              "stage": "Повторяю с меньшим объёмом рассуждений…"})
                    body = {**body, "think": cheaper}
                    continue
                # No cheaper declared level, or the cheaper attempt also burned
                # the whole limit on reasoning (templates that reason by
                # themselves ignore the level anyway): retry with thinking
                # explicitly off and a multiplied answer limit -- x4, then
                # x16 -- instead of failing with no visible answer.
                attempt += 1
                self._emit("chat_stage", {"task_id": task_id, "reset_answer": True,
                                          "stage": "Повторяю с меньшим объёмом рассуждений…"})
                bigger = min(65536, base_num_predict * (4 if attempt == 1 else 16))
                body = self._chat_body(
                    model, messages, extra, False, meta,
                    {**settings, "num_predict": bigger})
                continue
            self._log_empty_answer(model, result, reason, attempt, meta["num_predict"])
            raise RuntimeError(self._empty_answer_message(result, truncated, reason, attempt))
        if continued_answer:
            result = {**result, "answer": continued_answer + result["answer"],
                      "visible_answer": continued_answer + result["visible_answer"]}
        meta.update(truncated=truncated, truncation_reason=reason, done_reason=result["done_reason"],
                    context_exact=result["eval_count"] is not None and result["prompt_eval_count"] is not None)
        if show_thinking and result.get("thinking"):
            meta["thinking"] = result["thinking"]
            if result.get("thinking_elapsed") is not None:
                meta["thinking_elapsed"] = result["thinking_elapsed"]
        return result["answer"], result["speed"], result["reported"]
