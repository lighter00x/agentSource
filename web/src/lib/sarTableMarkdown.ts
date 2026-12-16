import MarkdownIt from "markdown-it";

const renderer = new MarkdownIt({ html: true, linkify: false });
const tableTags = new Set(["TABLE", "CAPTION", "THEAD", "TBODY", "TFOOT", "TR", "TH", "TD", "BR", "SUB", "SUP"]);

renderer.renderer.rules.html_inline = (tokens, index) => renderer.utils.escapeHtml(tokens[index]!.content);
renderer.renderer.rules.image = (tokens, index) => renderer.utils.escapeHtml(tokens[index]!.content);
renderer.renderer.rules.html_block = (tokens, index) => {
  const html = tokens[index]!.content;
  if (!/^\s*<table(?:\s|>)/i.test(html)) return renderer.utils.escapeHtml(html);

  // The template is inert. Rebuild only table elements and text before inserting into the page.
  const template = document.createElement("template");
  template.innerHTML = html;
  const safe = document.createElement("div");
  for (const table of template.content.children) {
    if (table.tagName === "TABLE") appendTableNode(safe, table);
  }
  return safe.innerHTML || renderer.utils.escapeHtml(html);
};

function appendTableNode(parent: HTMLElement, node: Node): void {
  if (node.nodeType === Node.TEXT_NODE) {
    parent.append(document.createTextNode(node.textContent ?? ""));
    return;
  }
  if (!(node instanceof Element) || !tableTags.has(node.tagName)) return;
  const cell = document.createElement(node.tagName.toLowerCase());
  if (node.tagName === "TD" || node.tagName === "TH") {
    for (const name of ["rowspan", "colspan"]) {
      const value = node.getAttribute(name);
      if (value && /^[1-9][0-9]{0,2}$/.test(value)) cell.setAttribute(name, value);
    }
  }
  for (const child of node.childNodes) appendTableNode(cell, child);
  parent.append(cell);
}

export function renderSarTableMarkdown(markdown: string): string {
  return renderer.render(markdown);
}
