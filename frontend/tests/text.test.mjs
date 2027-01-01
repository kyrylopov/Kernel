/* The text of an answer: formatting and the split into reasoning and answer. */
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { build } from "vite";
import { JSDOM } from "jsdom";

const entry = "text-entry.ts";
const bundle = await build({
  configFile: false,
  logLevel: "silent",
  plugins: [{
    name: "text-test-entry",
    resolveId: (id) => (id.endsWith(entry) ? id.replaceAll("\\", "/") : null),
    load: (id) =>
      id.endsWith("/tests/" + entry)
        ? `export { markdown } from "../src/markdown"; export { splitThinkingContent } from "../src/thinking";`
        : null,
  }],
  build: { write: false, minify: false, lib: { entry: "tests/" + entry, formats: ["iife"], name: "TextTest" } },
});
const { window } = new JSDOM("<body></body>", { runScripts: "outside-only" });
window.eval([bundle].flat()[0].output.find((o) => o.type === "chunk").code + "\nwindow.TextTest = TextTest;");
const { markdown, splitThinkingContent } = window.TextTest;

/* the page must keep the markup as it is: a repair by the browser means wrong nesting */
function render(text) {
  const html = markdown(text);
  window.document.body.innerHTML = html;
  assert.equal(window.document.body.innerHTML, html.replaceAll("&quot;", '"').replaceAll("&#39;", "'").replaceAll("&#64;", "@"));
  return window.document.body.innerHTML;
}

test("lists keep their numbers, stay whole and can be nested", () => {
  assert.equal(render("1. a\n2. b\n\n3. c"), '<ol start="1"><li>a</li><li>b</li><li>c</li></ol>');
  assert.equal(render("Шаги:\n- a\n* b\nещё о b"), "<p>Шаги:</p><ul><li>a</li><li>b<br>ещё о b</li></ul>");
  /* the text before an unindented block of code is a separate part of the answer */
  assert.equal(render("3. c\n\nТекст\n\n4. d"), '<ol start="3"><li>c</li></ol><p>Текст</p><ol start="4"><li>d</li></ol>');
  assert.equal(
    render("1. a\n   - b\n     - c\n   - d\n\n   Абзац\n2. e\n  - f\n\t- g"),
    '<ol start="1"><li>a<ul><li>b<ul><li>c</li></ul></li><li>d</li></ul><p>Абзац</p></li>' +
      "<li>e<ul><li>f<ul><li>g</li></ul></li></ul></li></ol>",
  );
  assert.equal(
    render("1. Код:\n   ```py\n   def f():\n       return 1\n   ```\n2. Всё"),
    '<ol start="1"><li>Код:<pre><code>def f():\n    return 1</code></pre></li><li>Всё</li></ol>',
  );
  assert.equal(render("В году\n1945. Конец"), "<p>В году<br>1945. Конец</p>");
});

test("headings of every level, quotes and tables", () => {
  assert.equal(render("# a\n## b\n### c\n#### d\n###### e\nТекст"), "<h1>a</h1><h2>b</h2><h3>c</h3><h4>d</h4><h4>e</h4><p>Текст</p>");
  assert.equal(render("> a **b**\n\n#c"), "<blockquote>a <strong>b</strong></blockquote><p>#c</p>");
  assert.equal(
    render("Таблица:\n| a | `x|y` |\n|---|:---:|\n| 1 | *2* |\nИтог"),
    "<p>Таблица:</p><table><thead><tr><th>a</th><th><code>x|y</code></th></tr></thead>" +
      "<tbody><tr><td>1</td><td><em>2</em></td></tr></tbody></table><p>Итог</p>",
  );
});

test("asterisks in code and formulas stay, a link shows its address", () => {
  assert.equal(
    render("Принимает `*args, **kwargs`, а **S** = 2*3*4 и x**2 + y**2, *важно*."),
    "<p>Принимает <code>*args, **kwargs</code>, а <strong>S</strong> = 2*3*4 и x**2 + y**2, <em>важно</em>.</p>",
  );
  assert.equal(
    render('[сайт](https://a.b/c_(d)?x=1&y=*z*), **[файл](docs/a.md "Имя")** и [https://a.b](https://a.b)'),
    "<p>сайт (https://a.b/c_(d)?x=1&amp;y=*z*), <strong>файл (docs/a.md)</strong> и https://a.b</p>",
  );
  assert.equal(render("run[0](x), m[i][j](y)"), "<p>run[0](x), m[i][j](y)</p>");
});

test("HTML of an answer is always shown as text", () => {
  for (const text of [
    "<img src=x onerror=alert(1)>",
    "- <b>a</b>\n\n## <script>x</script>",
    "`<i>` [<u>a</u>](javascript:alert(1))",
    "| <a> | b |\n|---|---|\n| <b> | \"' |",
    "@@BLOCK0@@ `x` @@BLOCK1@@",
  ]) {
    render(text);
    const tags = [...window.document.body.querySelectorAll("*")].map((el) => el.localName);
    assert.deepEqual(tags.filter((tag) => !/^(p|ul|li|h2|code|table|thead|tbody|tr|th|td)$/.test(tag)), []);
    assert.equal(window.document.body.querySelectorAll("[href],[src],[onerror]").length, 0);
  }
  assert.equal(window.document.body.textContent, "@@BLOCK0@@ x @@BLOCK1@@");
});

/* tests/test_chat_stream.py runs the same cases through ThinkFilter */
test("a mentioned <think> tag does not hide the answer", () => {
  for (const { text, answer, thinking } of JSON.parse(readFileSync("../tests/think_cases.json", "utf8")))
    assert.deepEqual({ ...splitThinkingContent(text) }, { answer: answer ?? text, thinking }, text);
});
