import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM, VirtualConsole } from "jsdom";

const wait = (ms = 60) => new Promise((r) => setTimeout(r, ms));

async function createApp(t, options = {}) {
  const errors = [];
  const log = new VirtualConsole();
  log
    .on("jsdomError", (e) => errors.push(String(e)))
    .on("error", (...args) =>
      errors.push(args.map((x) => x.stack || x).join(" ")),
    );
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
  w.HTMLElement.prototype.animate = () => ({
    cancel() {},
    finished: Promise.resolve(),
  });
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.ResizeObserver = class {
    observe() {}
    disconnect() {}
  };
  w.HTMLElement.prototype.scrollIntoView = () => {};
  w.HTMLCanvasElement.prototype.getContext = () => ({
    fillRect() {},
    getImageData() {
      return { data: new Uint8ClampedArray([32, 32, 32, 255]) };
    },
  });
  w.CSS = { escape: String, supports: () => true };

  const copied = [];
  const spoken = [];
  const savedSettings = [];
  Object.defineProperty(w.navigator, "clipboard", {
    configurable: true,
    value: {
      writeText: async (text) => {
        copied.push(text);
      },
      readText: async () => "",
    },
  });

  const models = options.models || [
    { id: "muse-glimmer-1.5", name: "muse-glimmer-1.5", installed: true },
    { id: "toggle-model", name: "toggle-model", installed: true },
    { id: "no-think-model", name: "no-think-model", installed: true },
  ];
  const thinkingMap = options.thinkingMap || {
    "muse-glimmer-1.5": {
      mode: "levels",
      values: ["low", "medium", "high", "xhigh"],
      default: "xhigh",
      source: "declared",
    },
    "toggle-model": {
      mode: "toggle",
      values: [false, true],
      default: true,
      source: "declared",
    },
    "no-think-model": {
      mode: "none",
      values: [],
      default: null,
      source: "unsupported",
    },
  };

  const chats = options.chats || [];
  const settings = {
    theme: options.theme || "dark",
    language: "ru",
    show_thinking: options.show_thinking ?? true,
    model: options.model || "muse-glimmer-1.5",
    thinking_level: options.thinking_level || "medium",
    thinking_by_model: options.thinking_by_model || {},
  };

  w.pywebview = {
    api: {
      bootstrap: async () => ({
        app: { name: "Kernel AI", version: "test" },
        developer_build: false,
        developer_settings: {},
        settings,
        appearance: { version: 1, draft: { base: settings.theme, values: {} }, selected: "t", profiles: [] },
        chats,
        history_error: false,
        models,
        model_catalog: { path: "models.json", count: models.length, error: null },
        ollama: { installed: true, running: true },
        voice: { ready: false, quality: "small", language: "Русский" },
        tts: { voices: ["ru"], voice: "ru" },
        metrics: {},
      }),
      get_models: async () => models,
      get_model_thinking: async (id) => thinkingMap[id],
      refresh_models: async () => ({ ok: true, error: null, models }),
      get_voice_status: async () => ({ ready: false }),
      get_connection_status: async () => ({ installed: true, running: true }),
      get_chats: async () => chats,
      update_setting: async (key, value) => {
        savedSettings.push([key, value]);
        settings[key] = value;
        return { ok: true };
      },
      set_chat_model: async () => ({ ok: true }),
      set_chat_options: async () => ({ ok: true }),
      send_message: async () => ({
        ok: true,
        task_id: "task-1",
        chat_id: "chat-1",
        user_message: { role: "user", content: "Привет" },
      }),
      speak: async (text) => {
        spoken.push(text);
        return { ok: false, error: "off" };
      },
      get_metrics: async () => ({}),
      check_updates: async () => ({ ok: true, update: null }),
      get_ollama_info: async () => ({
        ok: true,
        installed: true,
        managed: false,
        running: true,
        version: "0.40",
        autoupdate: false,
        last_checked: null,
      }),
      code_state: async () => ({ ok: true, chats: [], projects: [], settings: {} }),
    },
  };

  w.eval(readFileSync("dist/index.html", "utf8").match(/<script[^>]*>([\s\S]*?)<\/script>/)?.[1] || "");
  const scriptSrc = html.match(/src="([^"]+\.js)"/)?.[1];
  if (scriptSrc) {
    const js = readFileSync("dist/" + scriptSrc.replace(/^\.?\//, ""), "utf8");
    w.eval(js);
  }
  await wait(120);
  w.dispatchEvent(new w.Event("pywebviewready"));
  await wait(120);

  return { w, d, errors, copied, spoken, savedSettings, settings };
}

test("per-model thinking controls: Kernel Code levels for every model, and persistence", async (t) => {
  const { w, d, errors, savedSettings } = await createApp(t);
  assert.deepEqual(errors, []);

  // Same four levels as Kernel Code; the declared xhigh default maps to "max"
  const sel = d.getElementById("settingThinking");
  assert.deepEqual(
    [...sel.options].map((o) => o.textContent),
    ["Низкий", "Средний", "Высокий", "Максимальный"],
  );
  assert.equal(sel.value, "max");
  assert.match(d.getElementById("modelTrigger").textContent, /Максимальный/);
  assert.ok(d.getElementById("chatThinking"));
  assert.ok(d.getElementById("addChatModel"));
  assert.match(d.getElementById("chatModelRefresh").textContent, /Обновить список моделей/);

  // Changing level saves per model in thinking_by_model
  sel.value = "medium";
  sel.dispatchEvent(new w.Event("change"));
  await wait(40);
  const byModelSave = savedSettings.find(([k]) => k === "thinking_by_model");
  assert.ok(byModelSave);
  assert.equal(byModelSave[1]["muse-glimmer-1.5"], "medium");

  // Switch to toggle-only model: still the Kernel Code slider, no on/off switch;
  // its declared default (on) maps to the highest level
  const modelSelect = d.getElementById("modelSelect");
  modelSelect.value = "toggle-model";
  modelSelect.dispatchEvent(new w.Event("change"));
  await wait(80);
  assert.equal(d.getElementById("settingThinkingToggle"), null);
  assert.ok(d.querySelector(".thinking-track"));
  assert.equal(sel.value, "max");

  // Switch to model without thinking: the slider is still there, as in Kernel Code
  modelSelect.value = "no-think-model";
  modelSelect.dispatchEvent(new w.Event("change"));
  await wait(80);
  assert.ok(d.querySelector(".thinking-control"));

  // Switch back to muse-glimmer-1.5: previously chosen "medium" is remembered
  modelSelect.value = "muse-glimmer-1.5";
  modelSelect.dispatchEvent(new w.Event("change"));
  await wait(80);
  assert.equal(sel.value, "medium");
});

test("reasoning block: auto-open while thinking, auto-collapse on answer, copy & speak exclude reasoning", async (t) => {
  const { w, d, errors, copied, spoken } = await createApp(t, {
    show_thinking: true,
    chats: [
      {
        id: "old-chat",
        title: "Old chat",
        model: "muse-glimmer-1.5",
        messages: [
          { role: "user", content: "Old question" },
          { role: "assistant", content: "<think>Old tag reasoning</think>\n\nClean old answer" },
        ],
      },
    ],
  });
  assert.deepEqual(errors, []);

  // Trigger a live streaming turn
  const input = d.getElementById("promptInput");
  input.value = "Привет";
  d.getElementById("sendButton").click();
  await wait(80);

  // Emit thinking chunk: block must be open with header "Думаю…"
  w.dispatchEvent(
    new w.CustomEvent("chat_chunk", {
      detail: { task_id: "task-1", text: "", thinking: "Сначала подумаю…" },
    }),
  );
  await wait(80);
  let block = d.querySelector(".reasoning-block");
  assert.ok(block, "reasoning block should render during thinking");
  assert.ok(block.classList.contains("is-open"), "reasoning block should be open while thinking");
  assert.equal(d.querySelector(".reasoning-label").textContent, "Думаю…");

  // Answer starts: block must auto-collapse
  w.dispatchEvent(
    new w.CustomEvent("chat_chunk", {
      detail: { task_id: "task-1", text: "Готовый ответ.", thinking: "" },
    }),
  );
  await wait(80);
  block = d.querySelector(".reasoning-block");
  assert.ok(!block.classList.contains("is-open"), "reasoning block should collapse when answer starts");

  // Complete generation with thinking_elapsed = 4.2 -> "Рассуждал 4 с"
  w.dispatchEvent(
    new w.CustomEvent("chat_done", {
      detail: {
        task_id: "task-1",
        chat_id: "chat-1",
        answer: "Готовый ответ.",
        thinking: "Сначала подумаю…",
        thinking_elapsed: 4.2,
      },
    }),
  );
  await wait(80);
  assert.equal(d.querySelector(".reasoning-label").textContent, "Рассуждал 4 с");

  // Copy and Speak must take ONLY the answer
  const assistant = d.querySelector(".message.assistant");
  assistant.querySelector('[aria-label="Копировать"]').click();
  await wait(30);
  assert.equal(copied.at(-1), "Готовый ответ.");

  assistant.querySelector('[aria-label="Озвучить"]').click();
  await wait(30);
  assert.equal(spoken.at(-1), "Готовый ответ.");

  // Manual toggle stays open
  const toggleBtn = assistant.querySelector(".reasoning-toggle");
  toggleBtn.click();
  await wait(30);
  assert.ok(assistant.querySelector(".reasoning-block").classList.contains("is-open"));
  assert.match(assistant.querySelector(".reasoning-body").textContent, /Сначала подумаю/);

  // Old chat with inline <think> tags still works cleanly
  const oldChatBtn = [...d.querySelectorAll(".history-item, .chat-item, button")].find((b) =>
    b.textContent?.includes("Old chat"),
  );
  if (oldChatBtn) {
    oldChatBtn.click();
    await wait(80);
    const oldAssistant = d.querySelector(".message.assistant");
    assert.ok(oldAssistant.querySelector(".reasoning-block"));
    assert.equal(oldAssistant.querySelector(".message-content").textContent.trim(), "Clean old answer");
    oldAssistant.querySelector('[aria-label="Копировать"]').click();
    await wait(30);
    assert.equal(copied.at(-1), "Clean old answer");
  }
});
