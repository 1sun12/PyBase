// The addresses of the pages, and the frame around them.
import { api, currentLogin, endLogin } from "./api.js";
import { backupsPage } from "./backups.js";
import { editCollectionPage, newCollectionPage, systemCollectionsPage } from "./collection.js";
import { el } from "./dom.js";
import { emailPage } from "./email.js";
import { jobsPage } from "./jobs.js";
import { loginPage } from "./login.js";
import { logPage, logsPage } from "./logs.js";
import { mayLeave, newRecordPage, recordPage } from "./record.js";
import { recordsPage } from "./records.js";
import { settingsPage } from "./settings.js";
import { sqlPage } from "./sql.js";
import { webhooksPage } from "./webhooks.js";

// An address after the #, and the function that fills the page: (view, ...groups of the address, the query after ?).
// It may return a promise. What it throws is shown on the page. The first h1 becomes the title of the tab.
const PAGES = [
  [/^\/new-collection$/, newCollectionPage],
  [/^\/system-collections$/, systemCollectionsPage],
  [/^\/collections\/([^/]+)\/edit$/, editCollectionPage],
  [/^\/logs$/, logsPage],
  [/^\/logs\/([^/]+)$/, logPage],
  [/^\/sql$/, sqlPage],
  [/^\/webhooks$/, webhooksPage],
  [/^\/backups$/, backupsPage],
  [/^\/jobs$/, jobsPage],
  [/^\/settings$/, settingsPage],
  [/^\/collections\/([^/]+)\/new-record$/, newRecordPage],
  [/^\/collections\/([^/]+)\/records\/([^/]+)$/, recordPage],
  [/^\/$/, home],
  [/^\/collections\/([^/]+)$/, recordsPage],
];

// The pages of the server, below the collections in the menu.
const SERVER = [["Logs", "#/logs"], ["SQL", "#/sql"], ["Webhooks", "#/webhooks"], ["Backups", "#/backups"], ["Jobs", "#/jobs"], ["Settings", "#/settings"]];

const root = document.getElementById("root");
let frame = null; // a promise of {node, name, collections, links, menu, main}
let turn = 0;

async function home(view) {
  const first = (await frame).collections.find((c) => !c.system);
  if (first) location.replace(hrefOf(first.name));
  else view.append(el("h1", {}, "No collections yet"), el("a", { href: "#/new-collection" }, "Create the first one"));
}

const hrefOf = (name) => `#/collections/${encodeURIComponent(name)}`;

/** The links to all collections with a search field. The system collections are in a group of their own. */
function collectionList(collections) {
  const groups = [["Collections", false], ["System", true]].map(([title, system]) => ({
    title: el("h2", {}, title),
    links: collections.filter((c) => c.system === system).map((c) => el("a", { href: hrefOf(c.name) }, c.name)),
  })).filter((group) => group.links.length);
  const none = el("p", { class: "muted", role: "status" });
  const search = el("input", {
    type: "search", placeholder: "Search collections", "aria-label": "Search collections", autocomplete: "off", spellcheck: "false",
    input: () => {
      const text = search.value.trim().toLowerCase();
      for (const { title, links } of groups) {
        for (const link of links) link.hidden = !link.textContent.toLowerCase().includes(text);
        title.hidden = links.every((link) => link.hidden);
      }
      none.textContent = groups.every(({ title }) => title.hidden) ? "No collection has this in its name." : "";
    },
  });
  return [search, none, ...groups.flatMap(({ title, links }) => [title, ...links])];
}

const serverLinks = () => [el("h2", {}, "Server"), ...SERVER.map(([text, href]) => el("a", { href }, text))];

async function openFrame() {
  const [{ meta }, { items }] = await Promise.all([
    api("GET", "settings?fields=meta"),
    // shortcut: the first 1000 collections, load more pages if anyone has that many
    api("GET", "collections?perPage=1000&skipTotal=1&sort=name&fields=name,system"),
  ]);
  const name = meta.appName;
  const nav = el("nav", { id: "nav", "aria-label": "Places" },
    el("strong", { class: "app-name" }, name),
    ...collectionList(items),
    el("a", { href: "#/system-collections" }, "System collections"),
    el("a", { href: "#/new-collection" }, "New collection"),
    ...serverLinks(),
    el("div", { class: "account" }, el("span", { class: "muted" }, currentLogin().email),
      el("button", { type: "button", class: "link", click: async () => { if (await mayLeave()) endLogin(); } }, "Log out")));
  const menu = el("button", {
    type: "button", "aria-controls": "nav", "aria-expanded": "false",
    click: () => menu.setAttribute("aria-expanded", String(menu.ariaExpanded !== "true")),
  });
  const main = el("main", { tabindex: "-1" });
  const node = el("div", { class: "frame" }, el("header", { class: "bar" }, el("strong", { class: "app-name" }, name), menu), nav, main);
  return { node, name, collections: items, links: [...nav.querySelectorAll("a")], menu, main };
}

function markCurrent({ links, menu }, path) {
  let current = null;
  for (const link of links) {
    const address = link.getAttribute("href").slice(1);
    link.removeAttribute("aria-current");
    if (path === address || path.startsWith(`${address}/`)) current = link;
  }
  current?.setAttribute("aria-current", "page");
  menu.textContent = current ? `${current.textContent}, change` : "Menu";
  menu.setAttribute("aria-expanded", "false");
}

function find(path) {
  for (const [pattern, page] of PAGES) {
    const match = path.match(pattern);
    try {
      if (match) return [page, match.slice(1).map(decodeURIComponent)];
    } catch { /* a broken % in the address */ }
  }
  return [(view) => view.append(el("h1", {}, "This page doesn't exist"), el("a", { href: "#/" }, "Go to the start")), []];
}

function showProblem(node, error) {
  node.replaceChildren(el("div", { class: "problem" },
    el("p", { class: "error", role: "alert" }, error.message), el("button", { type: "button", click: () => show() }, "Try again")));
}

async function show(note) {
  const mine = ++turn; // a slow answer must not replace a page that was opened later
  document.querySelector("dialog")?.close();
  document.title = "PyBase";
  const [, path, query] = location.hash.match(/^#?([^?]*)\??(.*)$/s);

  const special = path.startsWith("/auth/") ? emailPage(path.slice("/auth/".length)) : null;
  if (special) return root.replaceChildren(special);
  if (!currentLogin()) {
    frame = null;
    root.replaceChildren(loginPage(note));
    root.querySelector("input").focus();
    return;
  }

  let opened;
  try {
    opened = await (frame ??= openFrame());
  } catch (error) {
    if (mine !== turn) return;
    frame = null;
    showProblem(root, error);
    return;
  }
  if (mine !== turn) return;
  if (!opened.node.isConnected) root.replaceChildren(opened.node);

  const view = el("div", { class: "view" });
  opened.main.replaceChildren(view);
  opened.main.focus();
  markCurrent(opened, path || "/");
  const [page, groups] = find(path || "/");
  try {
    await page(view, ...groups, new URLSearchParams(query));
  } catch (error) {
    showProblem(view, error);
  }
  if (mine === turn) document.title = [view.querySelector("h1")?.textContent, opened.name].filter(Boolean).join(" - ");
}

let asking = false;
window.addEventListener("hashchange", async () => {
  if (asking) return; // the question is still open, and its answer counts for this address too
  asking = true;
  const leave = await mayLeave();
  asking = false;
  if (leave) show();
});
window.addEventListener("login", (event) => show(event.detail));
window.addEventListener("collections", () => { frame = null; show(); }); // one was created, changed or deleted
show();
