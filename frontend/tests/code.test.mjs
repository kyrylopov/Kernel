import test from "node:test";
import assert from "node:assert/strict";
import { build } from "vite";
import { JSDOM } from "jsdom";

// Build the real TS modules in memory. Loading the workspace this way lets us
// exercise native callback ordering without touching real projects or Ollama.
const bundle = await build({
  configFile: false,
  logLevel: "silent",
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  plugins: [{
    name: "code-test-entry",
    resolveId(id) {
      if (id.endsWith("code-entry.tsx")) return id.replaceAll("\\", "/");
    },
    load(id) {
      if (id.endsWith("/tests/code-entry.tsx")) return `
        import { snapshot } from "../src/Button";
        import { ApprovalDialog, ContextMeter } from "../src/code/Timeline";
        import { TerminalPanel } from "../src/code/TerminalPanel";
        export { CodeSession, startCodeSessionFresh } from "../src/code/codeStore";
        export { state } from "../src/chatStore";
        export function meter(value) {
          return snapshot(<ContextMeter value={value} />).firstElementChild;
        }
        export function terminal(s) {
          return snapshot(<TerminalPanel s={s} />);
        }
        export function approval(s, request) {
          return snapshot(<ApprovalDialog s={s} request={request} />);
        }
      `;
    },
  }],
  build: {
    write: false,
    minify: false,
    lib: {
      entry: "tests/code-entry.tsx",
      formats: ["iife"],
      name: "CodeTest",
    },
  },
});
const source = [bundle].flat()[0].output.find((o) => o.type === "chunk").code;
const p = { id: "project", path: "X:/example", name: "example" };
const other = {
  id: "b",
  project_id: p.id,
  title: "B",
  messages: [],
  changes: [],
};
const initial = {
  id: "a",
  project_id: p.id,
  title: "A",
  messages: [],
  changes: [],
};
const owner = { project_id: p.id, task_id: "a", run_id: "run" };
function setup(t) {
  const dom = new JSDOM("<body></body>", {
    url: "https://kernel.local/",
    runScripts: "outside-only",
    pretendToBeVisual: true,
  });
  const w = dom.window;
  w.ResizeObserver = class { observe() {} disconnect() {} };
  const api = {
    code_bootstrap: async () => ({
      ok: true,
      projects: [p],
      active_project_id: p.id,
      tasks: [other],
      settings: {},
      model: "local",
      limits: { text_chars: 8000 },
    }),
    code_refresh_models: async () => ({
      ok: true,
      running: true,
      models: [{ id: "local:latest", name: "Local", installed: true }],
    }),
    code_model_capabilities: async () => ({ ok: true, thinking: true }),
    code_set_read_only: async (_, read_only) => ({ ok: true, read_only }),
    code_get_task: async () => ({ ok: true, task: structuredClone(initial) }),
    code_select_project: async () => ({
      ok: true, project: p, tasks: [initial, other],
      task: structuredClone(initial),
    }),
    code_select_task: async () => ({ ok: true, task: structuredClone(other) }),
    code_create_task: async () => ({
      ok: true,
      task: structuredClone(initial),
    }),
  };
  w.pywebview = { api };
  w.eval(source);
  const questions = [];
  const answers = { confirm: true };
  const session = new w.CodeTest.CodeSession(async (question) => {
    questions.push(question);
    return answers.confirm;
  });
  session.active = true;
  const detach = session.listen();
  t.after(() => {
    detach();
    w.close();
  });
  const emit = (name, detail) =>
    w.dispatchEvent(new w.CustomEvent(name, { detail }));
  return {
    session, api, emit, questions, answers,
    meter: w.CodeTest.meter,
    terminal: w.CodeTest.terminal,
    approval: w.CodeTest.approval,
    state: w.CodeTest.state,
    freshStart: w.CodeTest.startCodeSessionFresh,
  };
}

test("the pending message uses the server-redacted text", async (t) => {
  const { session: s, api } = setup(t);
  await s.open();
  api.code_send = async () => ({ ok: true, ...owner, display_text: "[СКРЫТО]" });
  s.write({ text: "original sensitive input" });
  await s.send();
  assert.equal(s.task.messages.at(-1).text, "[СКРЫТО]");
  assert.equal(s.draft.text, "");
});

test("projects default to read-only and deny commands, reverts and unexpected edit requests", async (t) => {
  const { session: s, api, emit, terminal } = setup(t);
  await s.open();
  await s.newTask();
  assert.equal(s.readOnly, true);
  const panel = terminal(s);
  const input = panel.querySelector("#codeTerminalCommand");
  assert.equal(input.disabled, true);
  assert.match(input.placeholder, /Только чтение/);
  assert.equal(panel.querySelector("#codeTerminalRun").disabled, true);
  const calls = [];
  api.code_run_command = api.code_revert_change = async () => {
    calls.push("unexpected");
    return { ok: true };
  };
  s.setCommand("example");
  await s.execute();
  await s.revert("change");
  assert.deepEqual(calls, []);
  api.code_send = async () => ({ ok: true, ...owner });
  api.code_approve = async (...args) => {
    calls.push(args);
    return { ok: true };
  };
  s.write({ text: "review" });
  await s.send();
  emit("code_approval_request", {
    ...owner, kind: "write_file", request_id: "edit", expires_at: Date.now() / 1000 + 60,
  });
  assert.deepEqual(calls, [["edit", false]]);
  assert.equal(s.approvals.length, 0);
  assert.equal(s.canToggleReadOnly, false);
});

test("edits need explicit consent and a matching server reply for this project", async (t) => {
  const { session: s, api, questions, answers, terminal } = setup(t);
  await s.open();
  const calls = [];
  api.code_set_read_only = async (id, read_only) => {
    calls.push([id, read_only]);
    return { ok: true, read_only };
  };
  answers.confirm = false;
  await s.toggleReadOnly();
  assert.equal(calls.length, 0);
  assert.equal(s.readOnly, true);
  assert.ok(questions[0].focusCancel);
  assert.ok(questions[0].message.includes(p.path));
  assert.match(questions[0].message, /AppContainer/);
  assert.match(questions[0].message, /временной копии/);
  answers.confirm = true;
  await Promise.all([s.toggleReadOnly(), s.toggleReadOnly()]);
  assert.deepEqual(calls, [[p.id, false]]);
  assert.equal(s.readOnly, false);
  assert.equal(s.projects[0].read_only, false);
  const input = terminal(s).querySelector("#codeTerminalCommand");
  assert.equal(input.disabled, false);
  assert.match(input.placeholder, /временной копии/);
  await s.toggleReadOnly();
  assert.deepEqual(calls, [[p.id, false], [p.id, true]]);
  assert.equal(questions.length, 2);
  assert.equal(s.readOnly, true);
  api.code_set_read_only = async () => ({ ok: true });
  await s.toggleReadOnly();
  assert.equal(s.readOnly, true);
  assert.match(s.error, /не подтвердил/);
  api.code_set_read_only = async () => ({ ok: false, error: "busy" });
  await s.toggleReadOnly();
  assert.equal(s.error, "busy");
  assert.equal(s.readOnly, true);
});

test("access is taken from each project and is not restored locally when reopened", async (t) => {
  const { session: s, api, emit } = setup(t);
  await s.open();
  await s.toggleReadOnly();
  const second = { id: "two", name: "two", path: "X:/two" };
  const command = { ...owner, command_id: "cmd", command: "example" };
  emit("code_terminal_started", command);
  assert.equal(s.canToggleReadOnly, false);
  api.code_select_project = async (id) => ({
    ok: true, project: id === second.id ? second : { ...p, read_only: false }, tasks: [],
  });
  await s.selectProject(second.id);
  assert.equal(s.readOnly, true);
  assert.equal(s.canToggleReadOnly, true);
  emit("code_terminal_done", { ...command, code: 0 });
  await s.selectProject(p.id);
  assert.equal(s.readOnly, false);
  api.code_close_project = async () => ({ ok: true });
  await s.closeProject(p.id);
  api.code_select_project = async () => ({ ok: true, project: p, tasks: [] });
  await s.selectProject(p.id);
  assert.equal(s.readOnly, true);
});

test("command confirmations keep isolation instructions outside scrollable command text", async (t) => {
  const { session: s, approval } = setup(t);
  await s.open();
  await s.toggleReadOnly();
  for (const kind of ["manual", "command", "launch", "verify", "write_file"]) {
    const dialog = approval(s, { ...owner, kind, details: "example", expires_at: Date.now() / 1000 + 30 });
    const note = dialog.querySelector(".kc-isolation");
    if (kind === "write_file") {
      assert.equal(note, null);
      continue;
    }
    assert.match(note.textContent, /AppContainer/);
    assert.match(note.textContent, /временной копии/);
    assert.equal(note.closest(".kc-request"), null);
    assert.equal(note.parentElement, dialog.querySelector(".modal-actions").parentElement);
  }
});

test("local model verification errors keep the draft until a successful retry", async (t) => {
  const { session: s, api } = setup(t);
  const verify = api.code_model_capabilities;
  api.code_model_capabilities = async () => ({ ok: false, error: "OLLAMA_NO_CLOUD=1" });
  await s.open();
  assert.equal(s.capabilityError, "OLLAMA_NO_CLOUD=1");
  let calls = 0;
  api.code_send = async () => { calls++; return { ok: true, ...owner }; };
  s.write({ text: "draft" });
  await s.send();
  assert.equal(calls, 0);
  assert.equal(s.draft.text, "draft");
  api.code_model_capabilities = async () => { throw Error("untrusted response"); };
  await s.refreshModels();
  assert.match(s.capabilityError, /проверить локальную модель/);
  await s.send();
  assert.equal(calls, 0);
  api.code_model_capabilities = verify;
  await s.refreshModels();
  assert.equal(s.capabilityError, "");
  await s.send();
  assert.equal(calls, 1);
});

test("backup deletion needs separate consent, scoped to a task or to the selected project", async (t) => {
  const { session: s, api, questions, answers } = setup(t);
  const calls = [];
  api.code_delete_task = async () => ({ ok: true, archived: true });
  api.code_preview_archives = async (project, task) => {
    calls.push([project, task]);
    return { ok: true, count: task ? 1 : 7, bytes: 2048, skipped: 0, request_id: "ticket" };
  };
  api.code_purge_archives = async (...args) => {
    calls.push(args);
    return { ok: true, removed: args[2] ? 7 : 0 };
  };
  await s.open();
  await s.selectProject(p.id);
  answers.confirm = false;
  await s.remove(initial.id);
  assert.equal(s.task, null);
  assert.deepEqual([...s.tasks].map((x) => x.id), [other.id]);
  assert.deepEqual(calls, [[p.id, initial.id], [p.id, "ticket", false]]);
  assert.equal(questions[0].focusCancel, true);
  answers.confirm = true;
  await s.clearArchives();
  assert.deepEqual(calls.slice(-2), [[p.id, null], [p.id, "ticket", true]]);
  assert.match(questions[1].message, /7/);
  assert.equal(questions[1].focusCancel, true);
  assert.equal(s.error, "");
  api.code_delete_task = async () => ({ ok: true, archived: false });
  await s.remove(other.id);
  assert.equal(questions.length, 2);
  assert.equal(calls.length, 4);
});

test("a stale or empty archive preview cannot approve any deletion", async (t) => {
  const { session: s, api, questions } = setup(t);
  await s.open();
  await s.selectProject(p.id);
  const calls = [];
  api.code_purge_archives = async (...args) => {
    calls.push(args);
    return { ok: true, removed: 0 };
  };
  api.code_preview_archives = async () => ({
    ok: true, count: 0, bytes: 0, skipped: 1, request_id: null,
  });
  await s.clearArchives();
  assert.equal(questions[0].hideCancel, true);
  assert.equal(calls.length, 0);
  api.code_preview_archives = async () => {
    s.active = false;
    return { ok: true, count: 1, bytes: 1, skipped: 0, request_id: "ticket" };
  };
  await s.clearArchives();
  assert.equal(questions.length, 1);
  assert.deepEqual(calls, [[p.id, "ticket", false]]);
  assert.equal(s.error, "");
});

test("a fresh app launch opens a new Code chat but keeps saved projects in the sidebar", async (t) => {
  const { session: s, freshStart } = setup(t);
  freshStart();
  await s.open();
  assert.equal(s.project, null);
  assert.equal(s.task, null);
  assert.equal(s.tasks.length, 0);
  assert.deepEqual([...s.projects].map((p) => p.id), ["project"]);
  await s.selectProject("project");
  assert.equal(s.project?.id, "project");
  assert.equal(s.task?.id, "a");
});

test("a recreated project folder opens only after a question and keeps its tasks", async (t) => {
  const { session: s, api, questions, answers } = setup(t);
  api.code_bootstrap = async () => ({
    ok: true, projects: [], tasks: [], settings: {}, model: "local", limits: { text_chars: 8000 },
  });
  let confirmed = 0;
  api.code_pick_project_folder = async () => ({ ok: false, replaced: true, error: "other folder" });
  api.code_confirm_project_folder = async () => {
    confirmed++;
    return { ok: true, project: p, tasks: [other], task: null };
  };
  await s.open();
  answers.confirm = false;
  await s.selectProject();
  assert.deepEqual([s.project, confirmed, s.error, questions.length], [null, 0, "", 1]);
  assert.match(questions[0].message, /старые задачи останутся/);
  answers.confirm = true;
  await s.selectProject();
  assert.deepEqual([s.project?.id, confirmed, s.error], ["project", 1, ""]);
  assert.deepEqual([...s.tasks].map((x) => x.id), ["b"]);
});

test("damaged task files are named, the rest of the project opens", async (t) => {
  const { session: s, api } = setup(t);
  const bootstrap = await api.code_bootstrap();
  api.code_bootstrap = async () => ({ ...bootstrap, damaged_tasks: ["X:/tasks/broken.json"] });
  await s.open();
  assert.equal(s.tasks.length, 1);
  assert.match(s.error, /broken\.json/);
  s.report("");
  api.code_select_project = async () => ({
    ok: true, project: p, tasks: [other], task: null, damaged_tasks: ["X:/tasks/second.json"],
  });
  await s.selectProject("project");
  assert.match(s.error, /second\.json/);
});

test("the context ring follows each model call, including partial and missing counters", (t) => {
  const { meter } = setup(t);
  const render = (used, context_limit = 8192, exact = true) => {
    const button = meter({ ...owner, model: "local", used, context_limit, exact });
    const ring = button.querySelector("#codeContextRing");
    assert.equal(ring.getAttribute("pathLength"), "100");
    assert.equal(ring.getAttribute("stroke-dasharray"), "100 100");
    return {
      offset: Number(ring.getAttribute("stroke-dashoffset")),
      stroke: ring.getAttribute("stroke"),
      label: button.dataset.tip,
      detail: button.dataset.tipSub,
    };
  };
  for (const used of [null, 0, -1, NaN, Infinity]) {
    assert.equal(meter({ ...owner, model: "local", used, context_limit: 8192, exact: true }), null);
  }
  assert.equal(render(1, 0).offset, 100);
  assert.equal(render(1000).offset, 100 - 1000 / 8192 * 100);
  const partial = render(1000, 8192, false);
  assert.match(partial.label, /≈12,2%/);
  assert.match(partial.detail, /Приблизительное/);
  assert.equal(render(6144).stroke, "var(--tone-e2aa5e, #e2aa5e)");
  assert.equal(render(90, 100).stroke, "var(--danger)");
  const exact = render(30924, 32768);
  assert.match(exact.label, /94,4%/);
  assert.match(exact.detail, /Осталось 1\s844/);
  assert.match(exact.detail, /Точное/);
  assert.equal(render(8300).offset, 0);
  assert.match(render(8300).detail, /Осталось 0/);
});

test("context stays with its task, model and original request settings", async (t) => {
  const { session: s, api, emit, state } = setup(t);
  await s.open();
  const update = (used, changes = {}) =>
    emit("code_context", { ...owner, model: "local", used, context_limit: 8192, exact: true, ...changes });
  api.code_send = async () => {
    update(125);
    return { ok: true, ...owner };
  };
  api.code_select_task = async (_, id) => ({
    ok: true, task: structuredClone(id === "a" ? initial : other),
  });
  s.write({ text: "question" });
  await s.send();
  assert.equal(s.context.used, 125);
  update(600, { run_id: "stale" });
  update(700, { project_id: "unrelated" });
  assert.equal(s.context.used, 125);
  await s.selectTask("b");
  update(900);
  assert.equal(s.context, undefined);
  await s.selectTask("a");
  assert.equal(s.context.used, 900);
  state.settings.num_predict = 1024;
  update(1500, { exact: false });
  assert.equal(s.context, undefined);
  state.settings.num_predict = 4096;
  assert.equal(s.context.used, 1500);
  assert.equal(s.context.exact, false);
  emit("code_agent_done", { ...owner, ok: true });
  update(1600);
  state.settings.context_mode = "max";
  assert.equal(s.context, undefined);
  state.settings.context_mode = "auto";
  api.code_get_model = async () => ({ ok: true, model: "other" });
  await s.open();
  assert.equal(s.context, undefined);
  api.code_get_model = async () => ({ ok: true, model: "local:latest" });
  await s.open();
  assert.equal(s.context.used, 1500);
  emit("code_task_deleted", owner);
  await s.selectTask("a");
  assert.equal(s.context, undefined);
});
test("the initial draft survives folder cancellation and goes to a new task", async (t) => {
  const { session: s, api } = setup(t);
  api.code_bootstrap = async () => ({
    ok: true, projects: [], tasks: [], settings: {}, model: "local", limits: { text_chars: 8000 },
  });
  await s.open();
  s.write({ text: "new work" });
  await s.send();
  assert.ok(s.error);
  api.code_pick_project_folder = async () => ({ ok: false, cancelled: true });
  await s.selectProject();
  assert.equal(s.project, null);
  assert.equal(s.draft.text, "new work");
  api.code_pick_project_folder = async () => ({ ok: true, project: p, tasks: [other], task: other });
  await s.selectProject();
  assert.equal(s.task, null);
  assert.equal(s.draft.text, "new work");
  await s.newTask();
  assert.equal(s.draft.text, "new work");
  await s.selectTask(other.id);
  assert.equal(s.draft.text, "");
});
test("double send, early callbacks, switching and stopping the owner", async (t) => {
  const { session: s, api, emit } = setup(t);
  await s.open();
  assert.ok(s.available);
  let count = 0;
  api.code_send = async () => {
    count++;
    emit("code_task_changed", { project_id: p.id, task: initial });
    emit("code_agent_status", { ...owner, stage: "A" });
    emit("code_agent_text", { ...owner, text: "result", message_id: "1" });
    emit("code_agent_text", { ...owner, text: "result", message_id: "1" });
    return { ok: true, ...owner };
  };
  s.write({ text: "question" });
  await Promise.all([s.send(), s.send()]);
  assert.equal(count, 1);
  assert.equal(s.tasks.length, 2);
  assert.equal(s.task.messages.length, 2);
  assert.equal(s.run.stage, "A");
  await s.selectTask("b");
  s.write({ text: "draft B" });
  emit("code_agent_text", { ...owner, text: "late" });
  emit("code_agent_done", { ...owner, run_id: "old", ok: true });
  assert.equal(s.task.messages.length, 0);
  assert.equal(s.run.task.messages.length, 3);
  api.code_stop = async (id) => {
    assert.equal(id, "a");
    return { ok: true, stopped: true };
  };
  await s.stop();
  emit("code_agent_done", { ...owner, ok: true, stopped: true });
  assert.equal(s.run, null);
  assert.equal(s.draft.text, "draft B");
  assert.equal(s.task.id, "b");
});
test("negative replies preserve drafts and changes are accepted only once", async (t) => {
  const { session: s, api, emit } = setup(t);
  await s.open();
  await s.toggleReadOnly();
  s.write({ text: "draft" });
  api.code_send = async () => ({ ok: false, error: "error" });
  await s.send();
  assert.equal(s.draft.text, "draft");
  assert.equal(s.task.messages.length, 0);
  api.code_send = async () => ({ ok: true, ...owner });
  await s.send();
  const approvals = [];
  api.code_approve = async (id, value) => {
    approvals.push([id, value]);
    return { ok: true };
  };
  const request = {
    ...owner,
    kind: "write_file",
    request_id: "1",
    expires_at: Date.now() / 1000 + 60,
  };
  emit("code_approval_request", {
    ...request,
    expires_at: 0,
    request_id: "expired",
  });
  emit("code_approval_request", request);
  emit("code_approval_request", request);
  assert.equal(s.approvals.length, 1);
  await Promise.all([s.decide(request, false), s.decide(request, true)]);
  assert.deepEqual(approvals, [
    ["expired", false],
    ["1", false],
  ]);
});
test("manual terminal approval reaches the UI before the RPC resolves, clear keeps a running command", async (t) => {
  const { session: s, api, emit } = setup(t);
  await s.open();
  await s.toggleReadOnly();
  const command = {
    ...owner,
    task_id: null,
    command_id: "cmd",
    command: "example",
  };
  let resume;
  api.code_run_command = () =>
    new Promise((resolve) => {
      resume = resolve;
      emit("code_approval_request", {
        ...command,
        request_id: "manual",
        kind: "manual",
        expires_at: Date.now() / 1000 + 60,
      });
    });
  api.code_approve = async (id, ok) => {
    assert.equal(ok, true);
    emit("code_terminal_started", command);
    resume({ ok: true, command_id: "cmd" });
    return { ok: true };
  };
  s.setCommand("example");
  const running = s.execute();
  await s.decide(s.approvals[0], true);
  await running;
  const write = (text) =>
    emit("code_terminal_output", { ...command, stream: "stdout", text });
  write("line");
  write("line");
  assert.equal(s.log[0].lines[0].count, 2);
  for (let n = 0; n < 401; n++) write(String(n));
  assert.equal(s.log[0].lines.length, 400);
  s.clearTerminal();
  assert.equal(s.log.length, 1);
  emit("code_terminal_done", { ...command, code: 0 });
  s.clearTerminal();
  assert.equal(s.log.length, 0);
});

test("terminal events and visibility follow the task as well as the project", async (t) => {
  const { session: s, api, emit } = setup(t);
  await s.open();
  await s.newTask();
  const cmd = { ...owner, command_id: "agent", command: "test" };
  emit("code_terminal_started", cmd);
  emit("code_terminal_output", {
    ...cmd,
    task_id: "b",
    stream: "stdout",
    text: "foreign",
  });
  assert.equal(s.log[0].lines.length, 0);
  emit("code_terminal_output", { ...cmd, stream: "stdout", text: "owned" });
  assert.equal(s.log[0].lines[0].text, "owned");
  await s.selectTask("b");
  assert.equal(s.log.length, 0);
  api.code_get_model = async () => ({ ok: true, model: "uninstalled" });
  await s.open();
  assert.equal(s.available, false);
});
