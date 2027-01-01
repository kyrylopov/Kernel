// Standalone UI contract checks. Build in memory, use a fake desktop bridge.
import test from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { build } from "../frontend/node_modules/vite/dist/node/index.js";
import jsdom from "../frontend/node_modules/jsdom/lib/api.js";

const root = fileURLToPath(new URL("../frontend/", import.meta.url));
const result = await build({
  root, configFile: false, envFile: false, logLevel: "silent",
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  plugins: [{
    name: "approval-dialog-test",
    resolveId(id) {
      if (id.endsWith("approval-entry.tsx")) return id.replaceAll("\\", "/");
    },
    load(id) {
      if (id.endsWith("/tests/approval-entry.tsx")) return `
        import { createRoot } from "react-dom/client";
        import { flushSync } from "react-dom";
        import { ApprovalDialog } from "../src/code/Timeline";
        export { CodeSession } from "../src/code/codeStore";
        export function mount(s, request) {
          const root = createRoot(document.querySelector("main"));
          flushSync(() => root.render(<ApprovalDialog s={s} request={request} />));
          return () => root.unmount();
        }
      `;
    },
  }],
  build: {
    write: false, minify: false,
    lib: { entry: "tests/approval-entry.tsx", formats: ["iife"], name: "AuditUI" },
  },
});
const bundle = [result].flat()[0].output.find((o) => o.type === "chunk").code;

function setup(t, overrides = {}) {
  const { window: w } = new jsdom.JSDOM("<main></main>", {
    url: "https://kernel.invalid/", runScripts: "outside-only", pretendToBeVisual: true,
  });
  const calls = [];
  w.pywebview = { api: { code_approve: async (id, yes) => {
    calls.push([id, yes]);
    return { ok: true };
  } } };
  w.eval(bundle);
  const s = new w.AuditUI.CodeSession(async () => false);
  s.active = true;
  s.project = { id: "p", name: "workspace", path: "X:/fixture", read_only: false };
  s.projects = [s.project];
  s.task = { id: "t", title: "Fixture task", project_id: "p" };
  s.run = { id: "r", task: s.task, project: s.project, stopping: false };
  const request = {
    project_id: "p", task_id: "t", run_id: "r", request_id: "a", kind: "write_file",
    expires_at: Date.now() / 1000 + 60, title: "Write sample",
    details: "sample.txt\n+<b>sample</b>", payload: { path: "sample.txt" }, ...overrides,
  };
  s.approvals = [request];
  const unmount = w.AuditUI.mount(s, request);
  t.after(() => { unmount(); w.close(); });
  return { w, s, calls, doc: w.document, request };
}

test("focus starts on Deny and the preview shows plain text", t => {
  const { doc, request, calls } = setup(t);
  assert.equal(doc.activeElement.id, "codeDeny");
  assert.equal(doc.querySelector(".kc-request pre").textContent, request.details);
  assert.equal(doc.querySelector(".kc-request pre b"), null);
  assert.deepEqual(calls, []);
});

test("the isolation note remains outside the scrollable command preview", t => {
  const { doc } = setup(t, { kind: "verify", details: "long command\n".repeat(1000) });
  const note = doc.querySelector(".kc-isolation");
  assert.match(note.textContent, /AppContainer/);
  assert.equal(note.closest(".kc-request"), null);
  assert.equal(doc.activeElement.id, "codeDeny");
});

test("Escape declines the request", t => {
  const { doc, w, calls } = setup(t);
  doc.activeElement.dispatchEvent(new w.KeyboardEvent("keydown", {
    key: "Escape", bubbles: true, cancelable: true,
  }));
  assert.deepEqual(calls, [["a", false]]);
});

test("a double click only answers once", t => {
  const { doc, calls } = setup(t);
  const allow = doc.getElementById("codeApprove");
  allow.click();
  allow.click();
  assert.deepEqual(calls, [["a", true]]);
});

test("an expired request disables the Allow button", t => {
  const { doc, calls } = setup(t, { expires_at: 0 });
  assert.equal(doc.getElementById("codeApprove").disabled, true);
  doc.getElementById("codeApprove").click();
  assert.deepEqual(calls, []);
});

test("inactive workspace cannot approve a pending request", async t => {
  const { s, calls, request } = setup(t);
  s.active = false;
  await s.decide(request, true);
  assert.deepEqual(calls, [["a", false]]);
});

test("a stopping run cannot approve a pending request", async t => {
  const { s, calls, request } = setup(t);
  s.run.stopping = true;
  await s.decide(request, true);
  assert.deepEqual(calls, [["a", false]]);
});
