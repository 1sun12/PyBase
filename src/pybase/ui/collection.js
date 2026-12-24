// The pages for the collections themselves: create, change, rename, empty and delete them, with their fields and indexes.
import { api } from "./api.js";
import { authChanges, authOptions } from "./auth-options.js";
import { confirmDialog, el, field, form, message } from "./dom.js";
import { button, optionInput, select, textarea } from "./inputs.js";
import { apiRules, ruleChanges } from "./rules.js";

const TYPES = {
  base: "Records",
  auth: "Accounts, which are records that can log in",
  view: "Results of an SQL query, read-only",
};
const COMMON = {
  required: ["check", "Required"],
  hidden: ["check", "Hidden: only superusers see it"],
  presentable: ["check", "Shown as the title of a record"],
  help: ["text", "Help text", "For the people who fill it in"],
};
const DOMAINS = {
  onlyDomains: ["lines", "Only these domains", "One per line"],
  exceptDomains: ["lines", "All but these domains", "One per line"],
};
const maxSelect = (label) => ["int", label, "0 or 1 stores a single value, more store a list"];
// The options of every field type: [kind of input, label, hint]
const OPTIONS = {
  text: {
    min: ["int", "Shortest length"], max: ["int", "Longest length", "0 allows 5,000 characters"],
    pattern: ["text", "Pattern", "A regular expression that the text must match"],
    autogeneratePattern: ["text", "Fill in if empty", "A pattern for a random text, such as [a-z0-9]{8}"],
  },
  number: { min: ["number", "Smallest value"], max: ["number", "Largest value"], onlyInt: ["check", "Whole numbers only"] },
  bool: {},
  email: DOMAINS,
  url: DOMAINS,
  editor: { maxSize: ["int", "Largest size in bytes", "0 allows 5 MB"], convertURLs: ["check", "Convert links, for editors that support it"] },
  date: { min: ["date", "Earliest, in UTC"], max: ["date", "Latest, in UTC"] },
  autodate: { onCreate: ["check", "Set when a record is created"], onUpdate: ["check", "Set when a record is changed"] },
  select: { values: ["lines", "Values to choose from", "One per line"], maxSelect: maxSelect("Most values") },
  json: { maxSize: ["int", "Largest size in bytes", "0 allows 1 MB"] },
  relation: {
    collectionId: ["collection", "Links to records of"], maxSelect: maxSelect("Most links"), minSelect: ["int", "Fewest links"],
    cascadeDelete: ["check", "Delete the record when a record it links to is deleted"],
  },
  file: {
    maxSelect: maxSelect("Most files"), maxSize: ["int", "Largest file in bytes", "0 allows 5 MB"],
    mimeTypes: ["lines", "Only these file types", "One per line, such as image/png"],
    thumbs: ["lines", "Sizes of small previews", "One per line, such as 100x100 or 0x300"],
    protected: ["check", "Protected: downloads need a file token"],
  },
  password: {
    min: ["int", "Shortest length"], max: ["int", "Longest length", "0 allows 71 characters"],
    pattern: ["text", "Pattern", "A regular expression that the password must match"],
    cost: ["int", "Cost of the hash", "4 to 31. 0 is the default"],
  },
  geoPoint: {},
};
const EMPTY = { check: false, text: "", int: 0, number: null, date: "", lines: [], collection: "" };

const optionsOf = (type) => (type === "autodate"
  ? { ...OPTIONS.autodate, hidden: COMMON.hidden, presentable: COMMON.presentable }
  : { ...OPTIONS[type], ...COMMON });
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const plural = (count, one) => `${count.toLocaleString("en")} ${one}${count === 1 ? "" : "s"}`;
const isList = (f) => (f.maxSelect ?? 0) > 1;
const editAddress = (name) => `#/collections/${encodeURIComponent(name)}/edit`;

/** A field with the defaults of its type. Its id is random, because the API gives a field that comes back its old id and data. */
function newField(type, name = "", values = {}) {
  const options = Object.entries(optionsOf(type)).map(([key, [kind]]) => [key, EMPTY[kind]]);
  const id = type + crypto.getRandomValues(new Uint32Array(1))[0];
  return { ...Object.fromEntries(options), ...(type === "autodate" ? { onCreate: true } : {}), ...values, id, name, type };
}

/** The options that the API doesn't let anyone change. */
function lockedOptions(row, auth) {
  const { field: f, stored } = row;
  const locked = new Set(stored && f.type === "relation" ? ["collectionId"] : []);
  if (!f.system) return locked;
  if (f.primaryKey || (auth && ["password", "tokenKey"].includes(f.name))) locked.add("hidden").add("required");
  if (auth && f.name === "email") locked.add("hidden");
  if (f.type === "autodate") locked.add("onCreate").add("onUpdate");
  return locked;
}

// --- SQL of the indexes ---

/** Change the names in a piece of SQL, but not its texts in single quotes. */
const mapNames = (sql, change) => sql.replace(/'(?:[^']|'')*'|\w+/g, (part) => (part[0] === "'" ? part : change(part)));

/** An index as [the part up to the table, the columns and the condition]. */
function splitIndex(sql) {
  const [, head, rest] = sql.match(/^([\s\S]*?\son\s+[^\s(]+)([\s\S]*)$/i) ?? ["", sql, ""];
  return [head, rest];
}

const indexName = (sql) => sql.match(/\bindex\s+(?:if\s+not\s+exists\s+)?(\S+?)\s+on\s/i)?.[1].replace(/[`"'[\]]/g, "") ?? "";
/** The columns of an index in lower case, with commas between them and without their order. */
const columnsOf = (sql) => splitIndex(sql)[1].split(/\)\s*where\s/i)[0].replace(/\s+collate\s+\w+|\s+(asc|desc)\b/gi, "").replace(/[\s`"'[\]()]/g, "").toLowerCase();
const isUnique = (sql) => /^\s*create\s+unique\s/i.test(sql);

function usesColumn(sql, name) {
  let found = false;
  mapNames(splitIndex(sql)[1], (part) => { found ||= part.toLowerCase() === name.toLowerCase(); return part; });
  return found;
}

function renameColumn(sql, from, to) {
  const [head, rest] = splitIndex(sql);
  return head + mapNames(rest, (part) => (part.toLowerCase() === from.toLowerCase() ? to : part));
}

// --- the state of the form ---

// The forms with changes that aren't saved, so that they survive a look at another page or a login that has ended.
const kept = new Map(); // the id of the collection, or "" for a new one -> its state
window.addEventListener("login", (event) => { if (event.detail === "") kept.clear(); }); // logged out on purpose

/** One line of the table. `known` is the name that the indexes use, which differs from the field's while it's typed. */
const newRow = (f, stored = null, more = {}) => ({ field: f, known: f.name, stored, removed: false, open: false, ...more });

/** `draft` has all keys of the collection but fields and indexes, which are in `rows` and `indexes`. */
function newState(stored, isNew) {
  const { fields, indexes, ...draft } = structuredClone(stored);
  return {
    stored, isNew, draft,
    rows: fields.map((f, i) => newRow(f, isNew ? null : stored.fields[i])),
    indexes: indexes.map((sql) => ({ sql, isNew, open: false })),
    renaming: false,
  };
}

/** The indexes that are sent. One on a removed field can't stay. */
function liveIndexes({ rows, indexes }) {
  const live = new Set(rows.filter((r) => !r.removed).map((r) => r.field.name.toLowerCase()));
  const gone = rows.filter((r) => r.removed && !live.has(r.field.name.toLowerCase())).map((r) => r.field.name);
  return indexes.filter(({ sql }) => !gone.some((name) => usesColumn(sql, name)));
}

/** The parts of `value` that differ from `old`. The API merges objects, and replaces lists and everything else. */
function difference(value, old) {
  const out = {};
  for (const [key, now] of Object.entries(value)) {
    if (same(now, old?.[key])) continue;
    const isObject = now && old?.[key] && typeof now === "object" && !Array.isArray(now);
    out[key] = isObject ? difference(now, old[key]) : now;
  }
  return out;
}

/** What a save sends: the changes, and always the name, type, fields and indexes of a new collection. */
function patchOf(state) {
  const { stored, draft, rows, isNew } = state;
  const all = { ...draft };
  if (draft.type !== "view") {
    all.fields = rows.filter((r) => !r.removed).map((r) => r.field);
    // the API fills in the name of the table, but not if it's empty
    all.indexes = liveIndexes(state).map(({ sql }) => sql.replace(/(\son\s+)``/i, `$1\`${draft.name}\``));
  }
  const { name, type, fields, indexes } = all;
  return { ...(isNew ? { name, type, ...(fields ? { fields, indexes } : {}) } : {}), ...difference(all, stored) };
}

/** After a field got another name, use it where the collection refers to the field. Rules are texts, so the API checks those. */
function followRename(state, row) {
  const { name } = row.field;
  const from = row.known;
  row.known = name;
  if (!from || from === name) return;
  for (const index of state.indexes) {
    index.sql = renameColumn(index.sql, from, name);
    if (index.choice?.column === from) index.choice.column = name;
  }
  const { passwordAuth, oauth2 } = state.draft;
  if (passwordAuth) passwordAuth.identityFields = passwordAuth.identityFields.map((f) => (f === from ? name : f));
  for (const [key, value] of Object.entries(oauth2?.mappedFields ?? {})) if (value === from) oauth2.mappedFields[key] = name;
}

/** The changes in words: {title, text, lost}. `lost` means that data is gone after saving. */
function changesOf(state, records) {
  const { stored, draft, rows, indexes, isNew } = state;
  if (isNew) return ruleChanges(draft, stored); // a scaffold has only null rules, so this says what is opened
  const all = records === null ? "all records" : plural(records, "record");
  const changes = [];
  const add = (title, text = "") => changes.push({ title, text });
  const lose = (title, text) => (records === 0 ? add(title) : changes.push({ title, text: `${text} This can't be undone.`, lost: true }));
  if (draft.name !== stored.name) {
    add(`${stored.name} is renamed to ${draft.name}`, "All records are kept. Its address in the API changes, so change your apps too.");
  }
  for (const { field: f, stored: old, removed } of rows) {
    if (removed) {
      lose(`${old.name} is removed`, `Its ${old.type === "file" ? "files" : "values"} are lost in ${all}.`);
    } else if (!old) {
      add(`${f.name || "A new field"} is added`);
    } else if (f.id !== old.id) {
      lose(`${old.name} changes from ${old.type} to ${f.type}`, `Its values are lost in ${all}.`);
    } else {
      if (f.name !== old.name) add(`${old.name} is renamed to ${f.name}`, "All values are kept.");
      if (isList(old) && !isList(f)) {
        lose(`${f.name} stores a single value`, "Only the last one is kept in records that have several.");
      }
      const labels = Object.entries(optionsOf(f.type)).filter(([key]) => !same(f[key], old[key])).map(([, [, label]]) => label.split(":")[0]);
      if (labels.length) add(`${f.name} has new options`, labels.join(", "));
    }
  }
  const order = (list) => list.filter((id) => stored.fields.some((f) => f.id === id) && rows.some((r) => !r.removed && r.field.id === id));
  if (!same(order(rows.map((r) => r.field.id)), order(stored.fields.map((f) => f.id)))) add("The fields are in another order");
  const live = liveIndexes(state);
  for (const sql of stored.indexes) if (!live.some((i) => indexName(i.sql) === indexName(sql))) add(`The index ${indexName(sql)} is removed`);
  for (const index of indexes) {
    const old = stored.indexes.find((sql) => indexName(sql) === indexName(index.sql));
    if (!old) add(`The index ${indexName(index.sql)} is added`);
    else if (!same(old, index.sql) && live.includes(index)) add(`The index ${indexName(index.sql)} is changed`);
  }
  changes.push(...ruleChanges(draft, stored));
  if (draft.type === "auth") changes.push(...authChanges(draft, stored));
  if (draft.viewQuery !== stored.viewQuery) add("The query is changed", "Its fields follow the new query.");
  return changes;
}

// --- the parts of the page ---

/** The options of a field in a few words, for the table. */
function describe(f, nameOf) {
  const words = [];
  const size = (value) => (f.type === "date" ? value.slice(0, 16) : value.toLocaleString("en"));
  const unit = ["text", "password"].includes(f.type) ? " characters" : "";
  if (f.collectionId) words.push(`to ${nameOf(f.collectionId)}`);
  if (f.values?.length) words.push(f.values.join(" or "));
  if (f.min && f.max && unit) words.push(f.min === f.max ? `${size(f.max)}${unit}` : `${size(f.min)} to ${size(f.max)}${unit}`);
  else if (f.min) words.push(`${f.type === "date" ? "from" : "at least"} ${size(f.min)}${unit}`);
  else if (f.min === 0 && f.type === "number") words.push("at least 0");
  if ((f.max && !(f.min && unit)) || (f.max === 0 && f.type === "number")) words.push(`up to ${size(f.max)}${unit}`);
  if (isList(f)) words.push(`up to ${f.maxSelect}`);
  if (f.onlyInt) words.push("whole numbers");
  if (f.onlyDomains?.length) words.push(`only ${f.onlyDomains.join(", ")}`);
  if (f.exceptDomains?.length) words.push(`not ${f.exceptDomains.join(", ")}`);
  if (f.mimeTypes?.length) words.push(f.mimeTypes.join(", "));
  if (f.onCreate) words.push(f.onUpdate ? "set on every change" : "set when created");
  else if (f.onUpdate) words.push("set when changed");
  for (const key of ["protected", "required", "hidden"]) if (f[key]) words.push(key);
  return words.join(", ");
}

/** JSON with colours for the keys and texts, and without the secrets. */
function jsonView(value) {
  const parts = JSON.stringify(value, (key, inner) => (["secret", "clientSecret"].includes(key) ? "(hidden)" : inner), 2).split(/("(?:[^"\\]|\\.)*"(?::)?)/);
  return el("pre", {}, ...parts.map((part, i) => (i % 2 ? el("span", { class: part.endsWith(":") ? "json-key" : "json-text" }, part) : part)));
}

/** The errors of the API as {name of the input: {message}}. `ids` turns the position of a field or index into its name. */
function flatErrors(data, ids, names) {
  const out = {};
  const visit = (value, path) => {
    if (typeof value?.message !== "string" || typeof value.code !== "string") {
      for (const [key, inner] of Object.entries(value ?? {})) visit(inner, [...path, path.length === 1 ? ids[path[0]]?.[key] ?? key : key]);
      return;
    }
    let text = value.message;
    let name = path.join(".");
    for (let i = path.length; i > 0; i--) {
      const start = path.slice(0, i).join(".");
      const input = [start, `${start}.name`].find((n) => names(n));
      if (!input) continue;
      if (i === path.length - 1 && /^\d+$/.test(path[i])) text = `Line ${Number(path[i]) + 1}: ${text}`;
      name = input;
      break;
    }
    out[name] ??= { message: text };
  };
  visit(data, []);
  return out;
}

/** Ask for the name of the collection before its records are deleted. */
const confirmName = (title, action, name, text) => confirmDialog(title, action, "Cancel", el("p", {}, text),
  field(`Type ${name} to confirm`, { required: true, pattern: name, title: `Type ${name}`, autocomplete: "off", autocapitalize: "off", spellcheck: "false" }));

// --- the pages ---

/** Show the page of a collection again, with the new data in the frame too. */
function reopen(address) {
  history.replaceState(null, "", address);
  window.dispatchEvent(new CustomEvent("collections"));
}

export async function systemCollectionsPage(view) {
  const { items } = await api("GET", `collections?perPage=1000&skipTotal=1&sort=name&fields=name&filter=${encodeURIComponent("system = true")}`);
  view.append(
    el("header", { class: "request" }, el("strong", {}, "GET"), " /api/collections"),
    el("h1", {}, "System collections"),
    el("p", {}, "PyBase needs these for logins. You can change some of their options, but not rename or delete them."),
    el("ul", {}, ...items.map(({ name }) => el("li", {}, el("a", { href: editAddress(name) }, name)))));
}

export async function newCollectionPage(view) {
  const [scaffolds, collections, providers] = await Promise.all([api("GET", "collections/meta/scaffolds"), allCollections(), allProviders()]);
  const start = (type) => {
    const state = newState(scaffolds[type], true);
    if (type === "view") return state;
    for (const [name, values] of [["created", {}], ["updated", { onUpdate: true }]]) {
      state.rows.push(newRow(newField("autodate", name, values), null, { preset: true }));
    }
    return state;
  };
  openForm(view, kept.get("") ?? start("base"), {
    collections, providers, records: 0,
    // another type keeps the name and what was added by hand
    changeType: (old, type) => {
      const state = start(type);
      state.draft.name = old.draft.name;
      if (type !== "view") {
        state.rows.splice(-2, 0, ...old.rows.filter((r) => !r.field.system && !r.preset));
        state.indexes.push(...old.indexes.filter((i) => i.added));
      }
      return state;
    },
  });
}

export async function editCollectionPage(view, name) {
  const [stored, collections, providers] = await Promise.all([api("GET", `collections/${encodeURIComponent(name)}`), allCollections(), allProviders()]);
  let records = null;
  try {
    ({ totalItems: records } = await api("GET", `collections/${encodeURIComponent(name)}/records?perPage=1&fields=id`));
  } catch { /* the query of a view may be broken, and this is the page to repair it */ }
  const old = kept.get(stored.id);
  const state = old?.stored.updated === stored.updated ? old : newState(stored, false);
  openForm(view, state, { collections, providers, records });
}

const allCollections = async () => (await api("GET", "collections?perPage=1000&skipTotal=1&sort=name&fields=id,name,type")).items;

const allProviders = () => api("GET", "collections/meta/oauth2-providers");

function openForm(view, state, { collections, providers, records, changeType }) {
  const { stored, isNew } = state;
  const path = isNew ? "collections" : `collections/${encodeURIComponent(stored.name)}`;
  const key = isNew ? "" : stored.id;
  const nameOf = (id) => collections.find((c) => c.id === id)?.name ?? "a deleted collection";

  const top = el("div", { class: "top" });
  const fieldsNode = el("section", {});
  const indexesNode = el("section", {});
  const rulesNode = el("section", { "aria-label": "API rules" });
  const authNode = el("div", { class: "auth" });
  const changesNode = el("aside", { "aria-label": "What changes" });
  const saveNode = el("div", { class: "buttons save" });
  const node = form(save,
    el("div", { class: "parts" }, top, fieldsNode, rulesNode, indexesNode, authNode),
    el("div", { class: "side" }, changesNode, saveNode));
  node.classList.add("collection");

  // a closed part would hide what the browser complains about
  node.addEventListener("invalid", (event) => showInput(event.target), true);

  const showInput = (target) => {
    for (let part = target?.closest("details"); part; part = part.parentElement.closest("details")) part.open = true;
  };
  const input = (name) => [...node.elements].find((i) => i.name === name);

  let pressed = false;
  node.addEventListener("pointerdown", () => {
    pressed = true;
    for (const type of ["pointerup", "pointercancel"]) window.addEventListener(type, () => { pressed = false; }, { once: true });
  });

  /** Draw a part again after an input has changed. If that was by pressing a button, the button must still get its click. */
  function afterPress(draw) {
    if (pressed) return setTimeout(() => afterPress(draw), 20);
    const { name } = document.activeElement;
    draw();
    if (name && !document.activeElement.name) input(name)?.focus();
  }

  /** Draw a part again and put the focus on the element that `focus` finds. */
  function redraw(draw, focus) {
    draw();
    drawChanges();
    const target = focus?.();
    target?.focus();
    target?.scrollIntoView({ block: "nearest" });
  }

  function drawTop() {
    const { draft } = state;
    const act = (send, done) => async ({ currentTarget: pressed }) => {
      top.querySelector(":scope > .error")?.remove();
      if (!await send.ask()) return pressed.focus();
      try {
        await api("DELETE", send.path);
      } catch (error) {
        top.append(el("p", { class: "error", role: "alert" }, error.message));
        return pressed.focus();
      }
      kept.delete(key);
      reopen(send.next);
      message(done);
    };
    const empty = {
      path: `${path}/truncate`, next: editAddress(stored.name),
      ask: () => confirmName(`Empty ${stored.name}?`, "Delete all records", stored.name,
        `${records === null ? "All records" : plural(records, "record")} will be deleted with their files, and so may records that link to them. Only a backup can bring them back.`),
    };
    const remove = {
      path, next: "#/",
      ask: () => confirmName(`Delete ${stored.name}?`, "Delete collection", stored.name, stored.type === "view"
        ? "Only the query is deleted. The records it shows stay in their own collections."
        : `The collection is deleted with ${records === null ? "all its records" : plural(records, "record")} and their files. Only a backup can bring it back.`),
    };
    const named = isNew || state.renaming || draft.name !== stored.name;
    top.replaceChildren(
      el("div", { class: "title" },
        el("h1", {}, isNew ? "New collection" : stored.name),
        ...(isNew || records === null ? [] : [el("a", { href: `#/collections/${encodeURIComponent(stored.name)}` }, plural(records, "record"))]),
        el("div", { class: "buttons" },
          ...(isNew || stored.system || named ? [] : [button("Rename", () => {
            state.renaming = true;
            redraw(drawTop, () => input("name"));
          })]),
          ...(isNew || stored.type === "view" || stored.name === "_superusers" ? [] : [button("Empty", act(empty, `${stored.name} is empty now.`), { class: "risky" })]),
          ...(isNew || stored.system ? [] : [button("Delete", act(remove, `${stored.name} is deleted.`), { class: "risky" })]))),
      ...(named ? [field("Name", {
        name: "name", value: draft.name, required: true, autocomplete: "off", autocapitalize: "off", spellcheck: "false",
        input: (event) => { draft.name = event.target.value.trim(); drawChanges(); },
      })] : []),
      ...(isNew ? [select("What it holds", Object.entries(TYPES), draft.type, (type) => {
        state = changeType(state, type);
        redraw(drawAll, () => input("type"));
      }, { name: "type" })] : []),
      ...(draft.type === "view" ? (() => {
        const result = el("div", { class: "query-result" });
        return [textarea("SQL query", draft.viewQuery, (query) => { draft.viewQuery = query; drawChanges(); }, {
          name: "viewQuery", required: true, rows: 6, class: "code", placeholder: "SELECT id, title FROM posts",
        }), button("Try the query", tryQuery(result)), result];
      })() : []));
  }

  function rowClass(row) {
    if (row.removed || (row.stored && row.field.id !== row.stored.id)) return "lost";
    return !isNew && !same(row.field, row.stored) ? "changed" : "";
  }

  function fieldCells(row) {
    const { field: f, stored: old, removed } = row;
    if (removed) return [[el("s", {}, old.name), ", will be removed"], [old.type], [describe(old, nameOf)]];
    const was = old && old.name !== f.name ? [" ", el("span", {}, `was ${old.name}`)] : [];
    return [[f.name || "New field", ...was], [f.type], [describe(f, nameOf)]];
  }

  function drawFields() {
    const { rows, draft } = state;
    if (draft.type === "view") {
      fieldsNode.replaceChildren(el("h2", {}, "Fields"), el("p", { class: "muted" }, "They follow the query, and are read again when you save."),
        ...(rows.length ? [fieldTable(rows.map((row) => el("tr", {}, ...cells(row))))] : []));
      return;
    }
    fieldsNode.replaceChildren(
      el("h2", {}, "Fields"),
      fieldTable(rows.flatMap((row) => drawRow(row))),
      button("Add field", () => {
        const row = newRow(newField("text"), null, { open: true });
        rows.push(row);
        redraw(drawFields, () => input(`fields.${row.field.id}.name`));
      }));
  }

  const fieldTable = (rows) => el("table", {},
    el("thead", {}, el("tr", {}, ...["Field", "Type", "Options"].map((text) => el("th", { scope: "col" }, text)),
      ...(state.draft.type === "view" ? [] : [el("td", {})]))),
    el("tbody", {}, ...rows));

  const cells = (row) => {
    const [name, ...rest] = fieldCells(row);
    return [el("th", { scope: "row" }, ...name), ...rest.map((text) => el("td", {}, ...text))];
  };

  function drawRow(row) {
    const { rows } = state;
    const label = () => row.field.name || "the new field";
    const line = el("tr", {});
    const open = (key) => () => node.querySelector(`[data-focus="${key}-${row.field.id}"]`);
    const draw = () => { // only this line, so that the input being typed in stays
      line.className = rowClass(row);
      line.replaceChildren(...cells(row), el("td", {}, row.removed
        ? button("Put back", () => { row.removed = false; redraw(drawFields, open("edit")); drawIndexes(); },
          { class: "link", "aria-label": `Put back ${label()}`, "data-focus": `back-${row.field.id}` })
        : button(row.open ? "Close" : "Edit", () => { row.open = !row.open; redraw(drawFields, open("edit")); },
          { class: "link", "aria-label": `${row.open ? "Close" : "Edit"} ${label()}`, "aria-expanded": String(row.open), "data-focus": `edit-${row.field.id}` })));
    };
    draw();
    if (!row.open || row.removed) return [line];

    const { system } = row.field;
    const locked = lockedOptions(row, state.draft.type === "auth");
    const update = () => { draw(); drawChanges(); };
    const move = (key, step) => button(key === "up" ? "Move up" : "Move down", () => {
      const from = rows.indexOf(row);
      rows.splice(from, 1);
      rows.splice(from + step, 0, row);
      redraw(drawFields, () => {
        const pressed = open(key)();
        return pressed.disabled ? open("edit")() : pressed;
      });
    }, { disabled: !rows[rows.indexOf(row) + step], "data-focus": `${key}-${row.field.id}` });
    const targets = collections.filter((c) => c.type !== "view" || c.id === row.field.collectionId);
    const options = Object.entries(optionsOf(row.field.type));
    const optionNode = ([key, option]) => optionInput(option, `fields.${row.field.id}.${key}`, row.field[key] ?? EMPTY[option[0]],
      (value) => { row.field[key] = value; update(); }, { locked: locked.has(key), collections: targets });
    const editor = el("div", { class: "editor" },
      ...(system ? [el("p", { class: "muted" }, "PyBase needs this field, so not everything can be changed.")] : []),
      field("Name", {
        name: `fields.${row.field.id}.name`, value: row.field.name, required: true, disabled: Boolean(system),
        autocomplete: "off", autocapitalize: "off", spellcheck: "false",
        input: (event) => { row.field.name = event.target.value.trim(); update(); },
        change: (event) => {
          if (!row.field.name) event.target.value = row.field.name = row.known;
          followRename(state, row);
          update();
          afterPress(drawIndexes);
        },
      }),
      select("Type", Object.keys(OPTIONS).map((type) => [type, type]), row.field.type, (type) => {
        const { name } = row.field;
        const shared = Object.fromEntries(Object.keys(COMMON).filter((key) => key in row.field).map((key) => [key, row.field[key]]));
        if (type === "autodate") for (const key of ["required", "help"]) delete shared[key];
        row.field = type === row.stored?.type ? { ...structuredClone(row.stored), name } : newField(type, name, shared);
        redraw(drawFields, () => input(`fields.${row.field.id}.type`));
      }, { name: `fields.${row.field.id}.type`, disabled: Boolean(system) }),
      ...options.filter(([, [kind]]) => kind !== "check").map(optionNode),
      el("div", { class: "checks" }, ...options.filter(([, [kind]]) => kind === "check").map(optionNode)),
      el("div", { class: "buttons" }, move("up", -1), move("down", 1),
        ...(system ? [] : [button("Remove", () => {
          if (row.stored) {
            row.field = structuredClone(row.stored);
            followRename(state, row);
            row.removed = true;
          } else {
            rows.splice(rows.indexOf(row), 1);
          }
          row.open = false;
          redraw(drawFields, () => open("back")() ?? fieldsNode.querySelector(":scope > button"));
          drawIndexes();
        }, { class: "risky" })])));
    return [line, el("tr", { class: "editing" }, el("td", { colspan: 4 }, editor))];
  }

  function drawAuth() {
    const { draft, rows } = state;
    authNode.hidden = draft.type !== "auth";
    if (authNode.hidden) return authNode.replaceChildren();
    const names = rows.filter((r) => !r.removed && r.field.name).map((r) => r.field.name);
    const unique = liveIndexes(state).filter(({ sql }) => isUnique(sql)).map(({ sql }) => columnsOf(sql));
    authNode.replaceChildren(...authOptions({
      state, providers, changed: drawChanges, redraw: (name) => redraw(drawAuth, () => input(name)),
      names: names.filter((name) => !["password", "tokenKey"].includes(name)),
      unique: names.filter((name) => unique.includes(name.toLowerCase())),
    }));
  }

  function drawIndexes() {
    drawAuth(); // it offers the fields with a unique index
    const { draft, indexes } = state;
    indexesNode.hidden = draft.type === "view";
    if (draft.type === "view") return;
    const live = liveIndexes(state);
    indexesNode.replaceChildren(
      el("div", { class: "title" }, el("h2", {}, "Indexes"), button("Add index", () => {
        // `choice` is what the menus say. It's kept here, because the indexes may be drawn again at any time
        const index = { sql: "", isNew: true, added: true, open: true, choice: { column: "", unique: false } };
        indexes.push(index);
        redraw(drawIndexes, () => indexesNode.querySelector("li:last-child select"));
      })),
      el("p", { class: "muted" }, "An index makes searching and sorting by a field faster. A unique one also refuses a value that another record has."),
      el("ul", {}, ...indexes.map((index, i) => drawIndex(index, i, live.includes(index)))));
  }

  function drawIndex(index, position, live) {
    const { draft, indexes, rows } = state;
    if (!live) return el("li", { class: "lost" }, el("code", {}, el("s", {}, index.sql)), el("span", {}, "Removed with its field"));
    const name = indexName(index.sql) || "the new index";
    // the API needs these to log people in
    const needed = isUnique(index.sql) && !index.added && (draft.system || (draft.type === "auth" && ["tokenkey", "email"].includes(columnsOf(index.sql))));
    const code = el("code", {}, index.sql || "New index");
    const line = el("li", { class: !isNew && !stored.indexes.includes(index.sql) ? "changed" : "" }, code);
    if (index.open) {
      const write = (sql) => { index.sql = sql; code.textContent = sql || "New index"; drawAuth(); drawChanges(); };
      const statement = textarea("SQL", index.sql, write, { name: `indexes.${position}`, required: true, rows: 2, class: "code" });
      if (index.added) { // a start for those who don't know the SQL
        const { choice } = index;
        const suggest = () => {
          if (!choice.column) return;
          const sql = `CREATE ${choice.unique ? "UNIQUE " : ""}INDEX \`idx_${draft.name}_${choice.column}\` ON \`${draft.name}\` (\`${choice.column}\`)`;
          statement.querySelector("textarea").value = sql;
          write(sql);
        };
        line.append(
          select("Field", rows.filter((r) => !r.removed && r.field.name).map((r) => [r.field.name, r.field.name]), choice.column, (column) => { choice.column = column; suggest(); }, { name: `index-field.${position}` }),
          optionInput(["check", "Unique"], `index-unique.${position}`, choice.unique, (unique) => { choice.unique = unique; suggest(); }));
      }
      line.append(statement);
    }
    const toggle = button(index.open ? `Close ${name}` : `Edit ${name}`, () => {
      index.open = !index.open;
      redraw(drawIndexes, () => indexesNode.querySelectorAll("li")[position].querySelector(".toggle"));
    }, { class: "link toggle", "aria-expanded": String(index.open) });
    line.append(el("div", { class: "links" }, toggle, ...(needed ? [] : [button(`Remove ${name}`, () => {
      indexes.splice(position, 1);
      redraw(drawIndexes, () => indexesNode.querySelector("button"));
    }, { class: "link" })])));
    return line;
  }

  function drawChanges() {
    const patch = patchOf(state);
    const dirty = isNew || Object.keys(patch).length > 0;
    if (dirty) kept.set(key, state);
    else kept.delete(key);
    const shown = { ...patch, ...(patch.fields ? { fields: "FIELDS" } : {}) };
    const json = jsonView(shown);
    for (const span of json.querySelectorAll("span")) if (span.textContent === '"FIELDS"') span.replaceWith(`[ ${plural(patch.fields.length, "field")} ]`);
    changesNode.replaceChildren(
      el("h2", {}, isNew ? "What will be sent" : "What changes"),
      ...changesOf(state, records).map(changeCard),
      ...(dirty ? [json] : [el("p", { class: "muted" }, "Nothing yet.")]));
    if (saveNode.childElementCount) return;
    saveNode.append(
      el("button", { class: "primary" }, isNew ? "Create collection" : "Save collection"),
      button("Discard", () => { kept.delete(key); reopen(location.hash); }));
  }

  const changeCard = ({ title, text, lost }) => el("div", { class: `change ${lost ? "lost" : "changed"}` }, el("strong", {}, title), ...(text ? [el("span", {}, text)] : []));

  function drawRules() {
    rulesNode.replaceChildren(...apiRules({ state, changed: drawChanges, redraw: (name) => redraw(drawRules, () => input(name)) }));
  }

  /** Run the query without saving, and show the fields and some records. */
  function tryQuery(result) {
    return async ({ currentTarget: pressed }) => {
      pressed.disabled = true;
      result.className = "query-result";
      try {
        const { fields, sample } = await api("POST", "collections/meta/dry-run-view", { query: state.draft.viewQuery });
        result.replaceChildren(
          el("p", { role: "status" }, `It works. Fields: ${fields.map((f) => `${f.name} (${f.type})`).join(", ")}.`),
          ...(sample.length ? [el("p", { class: "muted" }, `${plural(sample.length, "record")} as a sample:`), jsonView(sample)] : [el("p", { class: "muted" }, "It finds no records at the moment.")]));
      } catch (error) {
        result.replaceChildren(el("p", { class: "error", role: "alert" }, error.message));
      }
      pressed.disabled = false;
      pressed.focus();
    };
  }

  function drawAll() {
    drawTop();
    drawFields();
    drawIndexes();
    drawRules();
    drawChanges();
  }

  async function save() {
    const patch = patchOf(state);
    if (!isNew && !Object.keys(patch).length) return message("There is nothing to save.");
    const risky = isNew ? [] : changesOf(state, records).filter((change) => change.lost || change.opens);
    const title = risky.some((change) => change.lost) ? "Save and lose data?" : "Open this to everyone?";
    if (risky.length && !await confirmDialog(title, "Save anyway", "Cancel", ...risky.map(changeCard))) return;
    let saved;
    try {
      if (!isNew) {
        // the whole list of fields is sent, so a field that someone else has just added would be deleted
        const { updated } = await api("GET", `${path}?fields=updated`);
        if (updated !== stored.updated) throw new Error("Someone else has changed this collection in the meantime. Note your changes, then discard them to load the new version.");
      }
      saved = await api(isNew ? "POST" : "PATCH", path, patch);
    } catch (error) {
      showProblems(error, patch);
      throw error;
    }
    kept.delete(key);
    reopen(editAddress(saved.name));
    const closed = ["listRule", "viewRule", "createRule", "updateRule", "deleteRule"].every((rule) => saved[rule] === null);
    message(!isNew ? "Saved." : closed ? `${saved.name} is created. Only superusers can use it until you set its rules.` : `${saved.name} is created.`);
  }

  /** Open what has errors, and rename them after their inputs, where form() then puts them. */
  function showProblems(error, patch) {
    if (!error.data) return;
    const sent = { fields: (patch.fields ?? []).map((f) => f.id), indexes: liveIndexes(state).map((i) => state.indexes.indexOf(i)) };
    for (const position of Object.keys(error.data.fields ?? {})) {
      const row = state.rows.find((r) => r.field.id === sent.fields[position]);
      if (row) row.open = true;
    }
    for (const position of Object.keys(error.data.indexes ?? {})) {
      const index = state.indexes[sent.indexes[position]];
      if (index) index.open = true;
    }
    drawFields();
    drawIndexes();
    error.data = flatErrors(error.data, sent, input);
    for (const name of Object.keys(error.data)) showInput(input(name));
  }

  view.append(el("header", { class: "request" }, el("strong", { class: "write" }, isNew ? "POST" : "PATCH"), ` /api/${path}`), node);
  drawAll();
}
