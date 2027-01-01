/* Chat, settings and update questions in the built interface with a fake Python side. */
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM, VirtualConsole } from "jsdom";

const wait = (ms = 60) => new Promise((r) => setTimeout(r, ms));
const user = (content) => ({ role: "user", content });
const reply = (content) => ({ role: "assistant", content });

/* `api` adds or replaces bridge methods, `boot` replaces fields of the bootstrap answer */
async function createApp(t, { chats = [], settings = {}, models, api = {}, boot = {} } = {}) {
  const errors = [];
  const log = new VirtualConsole();
  log
    .on("jsdomError", (e) => errors.push(String(e)))
    .on("error", (...args) => errors.push(args.map((x) => x.stack || x).join(" ")));
  const html = readFileSync("dist/index.html", "utf8");
  const dom = new JSDOM(html, {
    url: "https://kernel.local/",
    runScripts: "outside-only",
    pretendToBeVisual: true,
    virtualConsole: log,
  });
  const w = dom.window;
  const d = w.document;
  t.after(() => w.close());
  w.structuredClone = structuredClone;
  w.HTMLElement.prototype.getAnimations = () => [];
  w.HTMLElement.prototype.animate = () => ({ cancel() {}, finished: Promise.resolve() });
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.ResizeObserver = class {
    observe() {}
    disconnect() {}
  };
  w.HTMLElement.prototype.scrollIntoView = () => {};
  w.HTMLCanvasElement.prototype.getContext = () => ({
    fillRect() {},
    getImageData: () => ({ data: new Uint8ClampedArray([32, 32, 32, 255]) }),
  });
  w.CSS = { escape: String, supports: () => true };

  models ??= [
    { id: "demo", name: "demo", installed: true },
    { id: "other", name: "other", installed: true },
  ];
  settings = { theme: "dark", language: "ru", model: "demo", ...settings };
  const saved = [];
  const emit = (type, detail) => w.dispatchEvent(new w.CustomEvent(type, { detail }));
  w.pywebview = {
    api: {
      bootstrap: async () => ({
        app: { name: "Kernel AI", version: "test" },
        developer_build: false,
        developer_settings: {},
        settings,
        appearance: { version: 1, draft: { base: "dark", values: {} }, selected: "t", profiles: [] },
        chats,
        history_error: false,
        models,
        model_catalog: { path: "models.json", count: models.length, error: null },
        ollama: { installed: true, running: true },
        voice: { ready: false, quality: "small", language: "Русский" },
        tts: { voices: ["ru"], voice: "ru" },
        metrics: {},
        ...boot,
      }),
      get_models: async () => models,
      get_model_thinking: async () => ({ mode: "none", values: [], default: null, source: "unsupported" }),
      refresh_models: async () => ({ ok: true, error: null, models }),
      get_voice_status: async () => ({ ready: false }),
      get_connection_status: async () => ({ installed: true, running: true }),
      get_chats: async () => chats,
      update_setting: async (key, value) => {
        saved.push([key, value]);
        return { ok: true };
      },
      set_chat_model: async () => ({ ok: true }),
      set_chat_options: async () => ({ ok: true }),
      get_metrics: async () => ({}),
      check_updates: async () => ({ ok: true, update: null }),
      get_ollama_info: async () => ({
        ok: true, installed: true, managed: false, running: true,
        version: "0.40.0", autoupdate: true, last_checked: null,
      }),
      ...api,
    },
  };
  const script = d.querySelector("script[src]").getAttribute("src");
  w.eval(readFileSync("dist/" + script.replace(/^\.?\//, ""), "utf8"));
  await wait(150);

  const texts = (selector) => [...d.querySelectorAll(selector)].map((el) => el.textContent.trim());
  const click = async (label, root = d) => {
    const button = [...root.querySelectorAll("button")].find((b) => b.textContent.trim() === label);
    assert.ok(button, "нет кнопки «" + label + "»");
    button.click();
    await wait();
  };
  return {
    w, d, emit, saved, texts, click, errors,
    openChat: (title) => click(title, d.getElementById("sidebar")),
    send: async (text) => {
      d.getElementById("promptInput").value = text;
      d.getElementById("sendButton").click();
      await wait();
    },
    dialog: () => d.querySelector(".modal"),
    choose: async (id, value) => {
      const select = d.getElementById(id);
      select.value = value;
      select.dispatchEvent(new w.Event("change"));
      await wait(20);
    },
  };
}

test("a message is not doubled when the saved chat arrives before the answer of send_message", async (t) => {
  const chat = { id: "chat", title: "Мой чат", model: "demo", messages: [user("Первое"), reply("Ответ 1")] };
  const sent = [];
  const app = await createApp(t, {
    chats: [chat],
    api: {
      send_message: async (payload) => {
        const user_message = user(payload.content);
        sent.push(payload.history.map((m) => m.content));
        /* Python saves the chat and tells the window about it before the call returns */
        app.emit("history_changed", [{ ...chat, messages: [...payload.history, user_message] }]);
        return { ok: true, task_id: "t" + sent.length, chat_id: "chat", user_message };
      },
    },
  });
  await app.openChat("Мой чат");
  for (const [index, text] of ["Второе", "Третье"].entries()) {
    await app.send(text);
    app.emit("chat_done", { task_id: "t" + (index + 1), chat_id: "chat", answer: "Ответ " + (index + 2) });
    await wait();
  }
  assert.deepEqual(app.texts(".message.user .message-content"), ["Первое", "Второе", "Третье"]);
  assert.deepEqual(sent[1], ["Первое", "Ответ 1", "Второе", "Ответ 2"]);
  assert.deepEqual(app.errors, []);
});

test("an event brings only the changed chat, the others keep their messages", async (t) => {
  /* what Python has; an answer is a copy made when it is sent */
  const chats = ["Первый", "Второй", "Третий"].map((title, i) => ({
    id: "chat" + i, title, model: "demo", updated: 10 - i, messages: [user("Вопрос " + title)],
  }));
  const event = (changed) =>
    chats.map(({ messages, ...chat }, i) => structuredClone(i === changed ? { ...chat, messages } : chat));
  const requests = [];
  const app = await createApp(t, {
    chats,
    boot: { chats: [] },
    api: {
      get_chats: () => {
        const answer = structuredClone(chats);
        return new Promise((resolve) => requests.push(() => resolve(answer)));
      },
    },
  });
  const answer = async () => {
    requests.shift()();
    await wait();
  };
  const listed = () => app.texts("#sidebar button").filter((text) => /^(Первый|Второй|Третий|Новый)/.test(text));
  const shown = async (title) => {
    await app.openChat(title);
    return app.texts(".message .message-content");
  };

  /* the first message is sent before the saved chats have come: their answer is already out of date */
  chats.unshift({ id: "new", title: "Новый", model: "demo", updated: 11, messages: [user("Срочно")] });
  app.emit("history_changed", event(0));
  await wait();
  assert.deepEqual(listed().filter((text) => text !== "Новый чат"), ["Новый"]);
  await answer();
  assert.equal(requests.length, 1);
  await answer();
  assert.equal(requests.length, 0);
  assert.deepEqual(listed().filter((text) => text !== "Новый чат"), ["Новый", "Первый", "Второй", "Третий"]);
  assert.deepEqual(await shown("Новый"), ["Срочно"]);

  /* an ordinary event: nothing has to be loaded again */
  Object.assign(chats[1], { updated: 12, messages: [...chats[1].messages, reply("Ответ")] });
  app.emit("history_changed", event(1));
  chats[2].title = "Второй, новое имя";
  app.emit("history_changed", event());
  assert.deepEqual(await shown("Первый"), ["Вопрос Первый", "Ответ"]);
  assert.deepEqual(await shown("Второй, новое имя"), ["Вопрос Второй"]);
  assert.deepEqual(await shown("Третий"), ["Вопрос Третий"]);
  assert.equal(requests.length, 0);

  /* an event was lost: the outdated chat is not offered until it is loaded */
  Object.assign(chats[3], { updated: 13, messages: [...chats[3].messages, reply("Пропущенный ответ")] });
  app.emit("history_changed", event());
  await wait();
  assert.equal(listed().includes("Третий"), false);
  await answer();
  assert.deepEqual(await shown("Третий"), ["Вопрос Третий", "Пропущенный ответ"]);
  assert.equal(requests.length, 0);
  assert.deepEqual(app.errors, []);
});

test("the reason of a failed request stays in its chat until the next request", async (t) => {
  const chats = ["Первый", "Второй"].map((title, i) => ({
    id: "chat" + i, title, model: "demo", messages: [user("Вопрос " + title), reply("Ответ " + title)],
  }));
  let task = 0;
  const app = await createApp(t, {
    chats,
    api: {
      send_message: async (payload) => {
        const user_message = user(payload.content);
        chats[0].messages = [...payload.history, user_message];
        app.emit("history_changed", structuredClone(chats));
        return { ok: true, task_id: "t" + ++task, chat_id: "chat0", user_message };
      },
    },
  });
  const failure = () => app.texts(".message.assistant .error-text");
  const fail = async () => {
    app.emit("chat_error", { task_id: "t" + task, chat_id: "chat0", error: "Модель не найдена." });
    await wait();
  };
  await app.openChat("Первый");
  await app.send("Ещё");
  await fail();
  assert.deepEqual(failure(), ["Ошибка: Модель не найдена."]);
  assert.deepEqual(app.texts(".message.user .message-content"), ["Вопрос Первый", "Ещё"]);
  /* there is no answer to copy, read aloud or repeat */
  assert.equal([...app.d.querySelectorAll(".message")].at(-1).querySelector("button"), null);

  await app.openChat("Второй");
  assert.deepEqual(failure(), []);
  await app.openChat("Первый");
  assert.deepEqual(failure(), ["Ошибка: Модель не найдена."]);

  /* the chat is not on the screen when the next request fails */
  await app.send("Снова");
  assert.deepEqual(failure(), []);
  await app.openChat("Второй");
  await fail();
  assert.deepEqual(failure(), []);
  await app.openChat("Первый");
  assert.deepEqual(failure(), ["Ошибка: Модель не найдена."]);

  await app.send("Последний раз");
  app.emit("chat_done", { task_id: "t3", chat_id: "chat0", answer: "Готово" });
  await wait();
  assert.deepEqual(failure(), []);
  assert.equal(app.texts(".message.assistant .message-content").at(-1), "Готово");
  assert.deepEqual(app.errors, []);
});

const AUTO = "Авто (по умолчанию)";

test("every context length can be sent, and a new chat starts with the saved options", async (t) => {
  const chat = {
    id: "chat", title: "Мой чат", model: "demo", messages: [user("Первое")],
    generation_options: { creativity: "Точнее", num_ctx_label: "8 192" },
  };
  const own = [], sent = [];
  const limits = { attachment_bytes: 1, total_attachment_bytes: 1, count: 1, text_chars: 8000 };
  const app = await createApp(t, {
    chats: [chat],
    settings: { creativity: "Креативнее", num_ctx_label: "16 384", context_mode: "manual" },
    api: {
      set_chat_options: async (id, options) => (own.push(options), { ok: true }),
      send_message: async (payload) => (sent.push({ ...payload.generation_options }), { ok: false, error: "x" }),
      code_bootstrap: async () => ({
        ok: true, projects: [], tasks: [], active_project_id: null, active_task_id: null,
        model: "demo", settings: {}, limits,
      }),
      code_refresh_models: async () => ({ ok: true, running: true, models: [] }),
      code_model_capabilities: async () => ({ ok: true }),
    },
  });
  const shown = () => ["settingCreativity", "settingContext"].map((id) => app.d.getElementById(id).value);
  const workspace = async (id) => {
    app.d.getElementById("modeSwitch").click();
    app.d.getElementById(id).click();
    await wait();
  };

  assert.deepEqual(shown(), ["Креативнее", "16 384"]);
  const lengths = [...app.d.getElementById("settingContext").options].map((o) => o.value);
  assert.equal(lengths.length, 10);
  app.saved.length = 0; /* the speech language is written at startup */
  for (const length of lengths) {
    await app.choose("settingContext", length);
    const mode = length === "max" ? "max" : length === AUTO ? "auto" : "manual";
    const label = length === "max" ? AUTO : length;
    assert.deepEqual(app.saved.splice(0), [
      ["creativity", "Креативнее"], ["num_ctx_label", label], ["context_mode", mode],
    ]);
    await app.send("Вопрос");
    assert.deepEqual(sent.pop(), {
      creativity: "Креативнее", num_ctx_label: label, ...(mode === "max" && { context_mode: "max" }),
    });
  }
  assert.deepEqual(own, []);

  /* an open chat keeps its own options and does not change the saved ones */
  await app.openChat("Мой чат");
  assert.deepEqual(shown(), ["Точнее", "8 192"]);
  await app.choose("settingContext", "32 768");
  assert.deepEqual(own.map((o) => ({ ...o })), [{ creativity: "Точнее", num_ctx_label: "32 768" }]);

  /* Kernel Code reads the saved options, so it also shows and changes them */
  await workspace("openCode");
  assert.deepEqual(shown(), ["Креативнее", "max"]);
  await app.choose("settingContext", "65 536");
  assert.equal(own.length, 1);
  await workspace("openChat");
  assert.deepEqual(shown(), ["Точнее", "32 768"]);

  app.d.getElementById("newChat").click();
  await wait();
  assert.deepEqual(shown(), ["Креативнее", "65 536"]);
  assert.deepEqual(app.errors, []);
});

test("saved options that are unknown or were not written do not block a new chat", async (t) => {
  let failing = false;
  const app = await createApp(t, {
    settings: { creativity: "?", num_ctx_label: "4 096" },
    api: { update_setting: async () => (failing ? { ok: false, error: "диск" } : { ok: true }) },
  });
  const context = app.d.getElementById("settingContext");
  assert.equal(app.d.getElementById("settingCreativity").value, "Сбалансированно");
  assert.equal(context.value, AUTO);
  await app.choose("settingContext", "32 768");
  failing = true;
  await app.choose("settingContext", "8 192");
  assert.equal(context.value, "32 768");
  assert.match(app.d.getElementById("toast").textContent, /Не удалось сохранить настройку/);
});

test("a new version is announced at startup unless the check is turned off", async (t) => {
  let asked = 0;
  const start = async (answer, settings = {}) => {
    const app = await createApp(t, { settings, api: { check_updates: async () => (asked++, answer) } });
    assert.deepEqual(app.errors, []);
    return app.d.getElementById("toast").textContent;
  };
  assert.match(await start({ ok: true, update: { version: "9.9" } }), /Доступна версия 9\.9/);
  assert.equal(await start({ ok: true, update: null }), "");
  assert.equal(await start({ ok: false, error: "нет сети" }), "");
  assert.equal(asked, 3);
  assert.equal(await start({ ok: true, update: { version: "9.9" } }, { check_updates: false }), "");
  assert.equal(asked, 3);
});

test("another speech quality is checked again before the microphone is used", async (t) => {
  let downloaded = true;
  const app = await createApp(t, {
    boot: { voice: { ready: false, quality: "small", language: "Русский", dictation_seconds: 600 } },
    api: {
      get_voice_status: async () => ({ ready: downloaded }),
      update_setting: async (key, value) => {
        if (key === "voice_quality") downloaded = value.startsWith("Точнее");
        return { ok: true };
      },
    },
  });
  const status = app.d.getElementById("voiceReadyText");
  assert.equal(app.d.getElementById("settingDictation").value, "600");
  assert.equal(status.textContent, "Whisper готов к работе.");
  await app.choose("settingVoiceQuality", "Быстрее (base, около 140 МБ)");
  assert.equal(status.textContent, "При первом использовании компоненты будут скачаны.");
  app.d.getElementById("micButton").click();
  await wait();
  assert.match(app.dialog().textContent, /Установить распознавание речи\?.*140/);
  await app.click("Не сейчас", app.dialog());
  await app.choose("settingVoiceQuality", "Точнее (small, около 470 МБ)");
  assert.equal(status.textContent, "Whisper готов к работе.");
  assert.deepEqual(app.errors, []);
});

test("Whisper and Piper with unknown files are not used until they are installed again", async (t) => {
  const started = [];
  let status = { ready: false, model: true, changed: true };
  const app = await createApp(t, {
    api: {
      get_voice_status: async () => status,
      prepare_voice: async () => (started.push("whisper"), { ok: true }),
      prepare_tts: async () => (started.push("piper"), { ok: true }),
      speak: async () => ({ ok: false, need_install: "tts", voice: "Денис (мужской)", changed: true }),
    },
  });
  const ask = async (id) => {
    app.d.getElementById(id).click();
    await wait();
    return app.dialog().textContent;
  };
  const text = await ask("micButton");
  assert.match(text, /Файлы Whisper на этом компьютере не прошли проверку/);
  assert.match(text, /примерно 9 МБ/);
  await app.click("Не сейчас", app.dialog());
  assert.deepEqual(started, []);
  await ask("micButton");
  await app.click("Установить", app.dialog());
  status = { ready: true, model: true, changed: false };
  app.emit("voice_install_done", { ok: true });
  await wait();
  assert.equal(app.d.getElementById("voiceReadyText").textContent, "Whisper готов к работе.");

  assert.match(await ask("testVoice"), /Файлы Piper на этом компьютере не прошли проверку.*голос Piper «Денис/);
  await app.click("Не сейчас", app.dialog());
  assert.deepEqual(started, ["whisper"]);
  assert.deepEqual(app.errors, []);
});

test("an answer cut off by a broken connection is marked as incomplete", async (t) => {
  const app = await createApp(t, {
    api: {
      send_message: async ({ content }) =>
        ({ ok: true, task_id: "t1", chat_id: "chat", user_message: user(content) }),
    },
  });
  await app.send("Вопрос");
  app.emit("chat_done", {
    task_id: "t1", chat_id: "chat", answer: "Начало", elapsed: 1,
    truncated: true, truncation_reason: "interrupted",
  });
  await wait();
  assert.deepEqual(app.texts(".message.assistant .message-content"), ["Начало"]);
  assert.deepEqual(app.texts(".answer-info strong"), ["Ответ неполный: связь с Ollama прервалась"]);
  assert.deepEqual(app.errors, []);
});

test("damaged files are reported at startup in windows that wait for the user", async (t) => {
  const app = await createApp(t, {
    boot: {
      load_problems: [
        { what: "settings", copy: "C:\\p\\settings-damaged-1.json" },
        { what: "chats", copy: "C:\\p\\chats-damaged-1.json", loaded: 5, chats: 1, messages: 2 },
      ],
      ollama: { installed: false, running: false },
    },
  });
  assert.equal(app.d.querySelectorAll(".modal").length, 1);
  assert.match(app.dialog().textContent, /Настройки сброшены.*settings-damaged-1\.json/);
  await app.click("Понятно", app.dialog());
  assert.match(app.dialog().textContent, /Загружено чатов: 5\. Не удалось прочитать чатов: 1, сообщений: 2\./);
  assert.match(app.dialog().textContent, /chats-damaged-1\.json/);
  await app.click("Понятно", app.dialog());
  assert.match(app.dialog().textContent, /Установить Ollama\?/);
  assert.deepEqual(app.errors, []);
});

const RELEASE = { version: "0.40.24", latest: "0.40.25", size: 1.5 * 2 ** 30, managed: true, update_available: true };

test("Ollama is updated only after a question with the version and the size", async (t) => {
  const started = [];
  let found = { ok: true, ...RELEASE, managed: false };
  const app = await createApp(t, {
    api: {
      check_ollama_update: async () => found,
      update_ollama: async (version) => (started.push(version), { ok: true }),
    },
  });
  const status = app.d.getElementById("ollamaUpdateStatus");
  const check = () => app.click("Проверить обновление");

  await check();
  assert.match(
    app.dialog().textContent,
    /Обновить Ollama\?Доступна версия 0\.40\.25, установлена 0\.40\.24\. Размер загрузки: 1,5 ГБ\..*будет остановлена и обновлена/,
  );
  /* the window may appear while the user is typing: Enter must not agree */
  assert.equal(app.d.activeElement.textContent, "Не сейчас");
  await app.click("Не сейчас", app.dialog());
  assert.equal(status.textContent, "Доступна версия Ollama 0.40.25.");
  assert.deepEqual(started, []);

  found = { ok: true, ...RELEASE };
  await check();
  assert.doesNotMatch(app.dialog().textContent, /остановлена/);
  await app.click("Обновить Ollama", app.dialog());
  assert.deepEqual(started, ["0.40.25"]);
  assert.equal(app.d.getElementById("taskTitle").textContent, "Скачиваю обновление Ollama…");

  found = { ok: true, busy: true };
  await check();
  assert.equal(status.textContent, "Обновление Ollama уже выполняется.");
  found = { ok: true, ...RELEASE, update_available: false };
  await check();
  assert.equal(status.textContent, "У вас актуальная версия Ollama.");
  assert.equal(app.dialog(), null);
  assert.deepEqual(app.errors, []);
});

test("a found Ollama update is offered, and the refused model is downloaded again after it", async (t) => {
  const started = [], pulled = [];
  const app = await createApp(t, {
    models: [{ id: "demo", name: "demo", installed: true }, { id: "new", name: "Новая", installed: false }],
    api: {
      update_ollama: async (version) => (started.push(version), { ok: true }),
      pull_model: async (id) => (pulled.push(id), { ok: true, task_id: "p" }),
    },
  });
  const offer = async (model, answer) => {
    app.emit("ollama_update_available", { ...RELEASE, model });
    await wait();
    const text = app.dialog().textContent;
    await app.click(answer, app.dialog());
    return text;
  };
  const finish = async (detail) => {
    app.emit("setup_done", detail);
    await wait();
  };

  assert.doesNotMatch(await offer(null, "Не сейчас"), /загрузка модели/);
  assert.deepEqual(started, []);
  assert.match(await offer("new", "Обновить Ollama"), /загрузка модели Новая начнётся снова/);
  await finish({ ok: false, error: "нет места" });
  assert.deepEqual(pulled, []);
  await offer("new", "Обновить Ollama");
  await finish({ ok: true, updated: true, version: "0.40.25" });
  assert.deepEqual(pulled, ["new"]);
  await finish({ ok: true, updated: true, version: "0.40.25" });
  assert.deepEqual(pulled, ["new"]);
  assert.equal(started.length, 2);
  assert.equal(app.dialog(), null);
  assert.deepEqual(app.errors, []);
});

test("both questions about installing Ollama warn about the one that is already there", async (t) => {
  let installs = 0;
  const app = await createApp(t, {
    models: [{ id: "new", name: "Новая", installed: false }],
    boot: { ollama: { installed: false, running: false } },
    api: {
      get_connection_status: async () => ({ installed: false, running: false }),
      install_ollama: async () => (installs++, { ok: true }),
    },
  });
  const warning = /значок возле часов будет закрыт, а ярлык автозапуска удалён/;
  assert.match(app.dialog().textContent, /^Установить Ollama\?/);
  assert.match(app.dialog().textContent, warning);
  await app.click("Не сейчас", app.dialog());
  await app.click("Установить", app.d.getElementById("modelGrid"));
  assert.match(app.dialog().textContent, /^Сначала нужна Ollama/);
  assert.match(app.dialog().textContent, warning);
  assert.equal(installs, 0);
  await app.click("Установить Ollama", app.dialog());
  assert.equal(app.dialog(), null);
  assert.equal(installs, 1);
  assert.deepEqual(app.errors, []);
});

test("a chat whose model was deleted takes the default model and says so", async (t) => {
  const chat = (id, model) => ({ id, title: "Чат " + id, model, messages: [user("Вопрос")] });
  const [demo, other] = ["demo", "other"].map((id) => ({ id, name: id, installed: true }));
  const app = await createApp(t, {
    chats: [chat("1", "gone"), chat("2", "demo")],
    settings: { model: "other" },
  });
  const model = app.d.getElementById("modelSelect"), toast = app.d.getElementById("toast");
  await app.openChat("Чат 2");
  assert.equal(model.value, "demo");
  assert.equal(toast.textContent, "");
  await app.openChat("Чат 1");
  assert.equal(model.value, "other");
  assert.match(toast.textContent, /Модели gone.* больше нет\. Вместо неё — other\./);

  /* Ollama that does not answer is not a reason to say that the model is gone */
  await app.openChat("Чат 2");
  toast.textContent = "";
  app.emit("model_operation_done", { ok: true, id: "x", models: [{ ...demo, installed: null }] });
  app.emit("model_operation_done", { ok: true, id: "x", models: [demo, other] });
  assert.equal(model.value, "demo");
  assert.equal(toast.textContent, "");
  app.emit("model_operation_done", { ok: true, id: "x", models: [other] });
  assert.equal(model.value, "other");
  assert.match(toast.textContent, /Модели demo.* больше нет/);
  assert.deepEqual(app.errors, []);
});

test("editing an early message asks first, because everything after it will be replaced", async (t) => {
  const chat = {
    id: "chat", title: "Мой чат", model: "demo",
    messages: [user("Первое"), reply("Ответ 1"), user("Второе"), reply("Ответ 2")],
  };
  const app = await createApp(t, { chats: [chat] });
  await app.openChat("Мой чат");
  const edit = async (index) => {
    app.d.querySelectorAll(".message.user .msg-dots")[index].click();
    await wait();
    await app.click("Изменить", app.d.querySelector('.float-menu[role="menu"]'));
  };
  const input = app.d.getElementById("promptInput");

  await edit(0);
  assert.match(app.dialog().textContent, /Сообщения после него будут удалены/);
  await app.click("Отмена", app.dialog());
  assert.equal(app.d.getElementById("editModeBar").hidden, true);
  assert.equal(input.value, "");

  await edit(0);
  await app.click("Изменить", app.dialog());
  assert.equal(app.d.getElementById("editModeBar").hidden, false);
  assert.equal(input.value, "Первое");

  /* only the reply follows the last message, so there is nothing to warn about */
  await edit(1);
  assert.equal(app.dialog(), null);
  assert.equal(input.value, "Второе");
  assert.deepEqual(app.errors, []);
});
