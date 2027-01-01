function safe(s: unknown) {
  return String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ] ?? c,
  );
}
const HEADING = /^(#{1,6}) +(.+)$/;
const QUOTE = /^&gt; (.+)$/;
const LIST_ITEM = /^( *)([-*]|\d{1,3}\.) +(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/;
const depth = (line: string) => line.length - line.trimStart().length;

export function markdown(text: string) {
  // Reserved placeholders must originate here, never in the supplied text.
  const source = safe(text).replace(/@@BLOCK/g, "&#64;&#64;BLOCK");
  const blocks: string[] = [];
  const restore = (html: string) =>
    html.replace(/@@BLOCK(\d+)@@/g, (_, i) => blocks[Number(i)] ?? _);
  /* text inside a kept block is not formatted */
  const keep = (html: string) => `@@BLOCK${blocks.push(restore(html)) - 1}@@`;

  const inline = (line: string) =>
    line
      /* other sites do not open in this window, so a link is shown as its text and address */
      .replace(
        /(?<![a-z\d\])])\[([^[\]]+)\]\(([^()\s]+(?:\([^()\s]*\)[^()\s]*)*)(?: [^()]*)?\)/gi,
        (_, label, address) =>
          label === address ? keep(address) : `${label} (${keep(address)})`,
      )
      /* asterisks next to a letter or a digit are multiplication: 2*3*4, x**2 */
      .replace(/(?<![a-z\d*])\*\*(.+?)\*\*/gi, "<strong>$1</strong>")
      .replace(
        /(?<![a-z\d*])\*([^\s*](?:[^*]*[^\s*])?)\*(?!\*)/gi,
        "<em>$1</em>",
      );

  function table(rows: string[]) {
    const cells = (line: string, tag: string) =>
      line
        .trim()
        .replace(/^\||\|$/g, "")
        .split("|")
        .map((cell) => "<" + tag + ">" + inline(cell.trim()) + "</" + tag + ">")
        .join("");
    return (
      "<table><thead><tr>" +
      cells(rows[0], "th") +
      "</tr></thead><tbody>" +
      rows
        .slice(2)
        .map((line) => "<tr>" + cells(line, "td") + "</tr>")
        .join("") +
      "</tbody></table>"
    );
  }

  function render(lines: string[], inItem = false): string {
    const isCode = (i: number) =>
      /^\s*@@BLOCK\d+@@\s*$/.test(lines[i]) &&
      restore(lines[i]).trim().startsWith("<pre>");
    const isTable = (i: number) =>
      lines[i].includes("|") && TABLE_RULE.test(lines[i + 1] ?? "");
    const startsBlock = (i: number) =>
      HEADING.test(lines[i]) ||
      QUOTE.test(lines[i]) ||
      LIST_ITEM.test(lines[i]) ||
      isCode(i) ||
      isTable(i);
    const skipBlank = (i: number) => {
      while (i < lines.length && !lines[i].trim()) i += 1;
      return i;
    };
    let html = "";
    let i = skipBlank(0);

    /* Items of one list. Deeper lines belong to an item, as well as text right under it. */
    function list(first: RegExpExecArray) {
      const indent = first[1].length;
      const ordered = first[2].length > 1;
      let items = "";
      let item: RegExpExecArray | null = first;
      while (
        item &&
        item[1].length < indent + 2 &&
        item[2].length > 1 === ordered
      ) {
        const body = [item[3]];
        /* the first deeper line shows how far the text of the item is indented */
        let offset = 0;
        for (i += 1; i < lines.length; i += 1) {
          const next = skipBlank(i);
          if (next === lines.length) break;
          const deeper = depth(lines[next]) >= indent + 2;
          if (!deeper && (next > i || startsBlock(i))) break;
          if (deeper)
            offset ||= Math.min(
              depth(lines[next]),
              item[1].length + item[2].length + 1,
            );
          body.push(lines[i].slice(Math.min(depth(lines[i]), offset)));
        }
        items += `<li>${render(body, true)}</li>`;
        const next = skipBlank(i);
        item = LIST_ITEM.exec(lines[next] ?? "");
        if (item) i = next;
      }
      return ordered
        ? `<ol start="${parseInt(first[2])}">${items}</ol>`
        : `<ul>${items}</ul>`;
    }

    while (i < lines.length) {
      const heading = HEADING.exec(lines[i]);
      const quote = QUOTE.exec(lines[i]);
      const item = LIST_ITEM.exec(lines[i]);
      if (item) {
        html += list(item);
      } else if (isTable(i)) {
        const start = i;
        while (i < lines.length && lines[i].includes("|")) i += 1;
        html += table(lines.slice(start, i));
      } else if (heading) {
        const tag = "h" + Math.min(heading[1].length, 4);
        html += `<${tag}>${inline(heading[2])}</${tag}>`;
        i += 1;
      } else if (quote) {
        html += `<blockquote>${inline(quote[1])}</blockquote>`;
        i += 1;
      } else if (isCode(i)) {
        html += lines[i].trim();
        i += 1;
      } else {
        const rows: string[] = [];
        do rows.push(inline(lines[i++]));
        while (i < lines.length && lines[i].trim() && !startsBlock(i));
        const paragraph = rows.join("<br>");
        html += inItem && !html ? paragraph : `<p>${paragraph}</p>`;
      }
      i = skipBlank(i);
    }
    return html;
  }

  const lines = source
    .replace(
      /(^[ \t]*)?```[\w+-]*\n?([\s\S]*?)```/gm,
      /* code inside a list item is indented together with its fence */
      (_, indent = "", code) =>
        indent +
        keep(
          `<pre><code>${code.replaceAll("\n" + indent, "\n").trim()}</code></pre>`,
        ),
    )
    .replace(/`([^`\n]+)`/g, (_, code) => keep(`<code>${code}</code>`))
    .split(/\r?\n/)
    .map((line) =>
      line.replace(/^[ \t]+/, (space) => space.replace(/\t/g, "    ")),
    );
  return restore(render(lines));
}
