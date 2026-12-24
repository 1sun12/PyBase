// The SQL console. A query only ever comes from the keyboard, never from the address, so a link can't make anyone run one.
import { api } from "./api.js";
import { confirmDialog, el, form } from "./dom.js";
import { button, textarea } from "./inputs.js";

const KEEP = 10;

let draft = ""; // so that a look at another page doesn't lose it
let earlier = []; // the last queries that ran. They are gone with the tab, and after a logout
window.addEventListener("login", (event) => {
  if (event.detail === "") {
    draft = "";
    earlier = [];
  }
});

/**
 * Whether a statement surely only reads, for the question before a change. A WITH can lead to a change, and a word in
 * a text or comment is reason enough to ask once too often.
 */
function onlyReads(query) {
  const text = query.replace(/^\s*(--[^\n]*\n\s*|\/\*[\s\S]*?\*\/\s*)*/, "");
  return /^(select|with|values)\b/i.test(text) && !/\b(insert|update|delete|replace\s+into)\b/i.test(text);
}

function answerOf({ execTime, affectedRows, columns, rows, truncated }) {
  const count = (n) => `${n.toLocaleString("en")} ${n === 1 ? "row" : "rows"}`;
  return [
    el("p", { role: "status" }, `${columns.length ? count(rows.length) : `${count(affectedRows)} changed`} in ${execTime.toLocaleString("en", { maximumFractionDigits: 1 })} ms.`),
    ...(truncated ? [el("p", { class: "problem-text" }, "There were more rows than an answer may hold, so the rest is left out. Use LIMIT and OFFSET.")] : []),
    ...(columns.length ? [el("div", { class: "table sql", tabindex: "0", role: "region", "aria-label": "Rows" }, el("table", {},
      el("thead", {}, el("tr", {}, ...columns.map(({ name, type }) => el("th", { scope: "col", title: type || null }, name)))),
      el("tbody", {}, ...rows.map((row) => el("tr", {}, ...row.map((value) => el("td", {}, value ?? el("span", { class: "muted" }, "null"))))))))] : []),
  ];
}

export function sqlPage(view) {
  const results = el("div", {});
  const history = el("details", { class: "queries" });

  function drawHistory() {
    history.hidden = !earlier.length;
    history.replaceChildren(el("summary", {}, "Earlier queries"), ...earlier.map((query) => button(query, () => {
      const input = node.elements.query;
      input.value = draft = query;
      input.focus();
    }, { class: "link" })));
  }

  const node = form(async () => {
    const query = draft.trim();
    if (!onlyReads(query)) {
      const sure = await confirmDialog("Change records with SQL?", "Run it", "Cancel",
        el("p", {}, "There is no undo. Validation, hooks, realtime and webhooks don't run, and the files of deleted records stay on the disk."),
        el("p", {}, "Make a backup first if you aren't sure."));
      if (!sure) return;
    }
    earlier = [query, ...earlier.filter((other) => other !== query)].slice(0, KEEP);
    drawHistory();
    results.replaceChildren();
    const answer = await api("POST", "sql", { query });
    results.replaceChildren(...answerOf(answer));
  },
  textarea("SQL query", draft, (value) => { draft = value; }, {
    name: "query", rows: 8, required: true, maxlength: 5000, class: "code", placeholder: "SELECT id, title FROM posts LIMIT 10",
    keydown: (event) => {
      if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      node.requestSubmit();
    },
  }),
  el("small", { class: "muted" }, "One SELECT, INSERT, UPDATE or DELETE. Ctrl+Enter runs it. Passwords and tokenKey read as null. Every query is written to the logs, so don't put secrets in it."),
  el("button", { class: "primary" }, "Run"));
  drawHistory();

  view.append(el("header", { class: "request" }, el("strong", { class: "write" }, "POST"), " /api/sql"), el("h1", {}, "SQL"), node, history, results);
}
