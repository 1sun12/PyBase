// The records of a collection: a table with a filter, sorting and paging, all part of the address.
import { api, ApiError } from "./api.js";
import { clearErrors, confirmDialog, el, field, form, message, showErrors } from "./dom.js";

const PER_PAGE = 50;
const MAX_TEXT = 200; // characters of a value in the table
const MAX_ITEMS = 3; // files or relations in one cell
const IMAGE = /\.(png|jpe?g|gif|webp)$/i; // what the server makes thumbnails of
const UNSORTABLE = ["json", "geoPoint"];
const LABELS = ["name", "title", "email"]; // shown for a related record if none of its fields is `presentable`

export const listAddress = (name, query = {}) => `#/collections/${encodeURIComponent(name)}${toQuery(query)}`;

export const recordAddress = (name, id) => `#/collections/${encodeURIComponent(name)}/records/${encodeURIComponent(id)}`;

export function toQuery(values) {
  const parts = Object.entries(values).filter(([, value]) => value).map(([key, value]) => `${key}=${encodeURIComponent(value)}`);
  return parts.length ? `?${parts.join("&")}` : "";
}

// --- values ---------------------------------------------------------------------------------

export const isMultiple = (f) => ["select", "relation", "file"].includes(f.type) && f.maxSelect > 1;
export const asList = (value) => (Array.isArray(value) ? value : value ? [value] : []);
const shorten = (text) => (text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT).toWellFormed()}…` : text);
const empty = () => el("span", { class: "muted" }, "–");

function some(items, show) {
  const rest = items.length - MAX_ITEMS;
  return [...items.slice(0, MAX_ITEMS).map(show), ...(rest > 0 ? [el("span", { class: "muted" }, `+${rest}`)] : [])];
}

function dateCell(value) {
  const date = new Date(value.replace(" ", "T"));
  if (Number.isNaN(date.getTime())) return value;
  return el("time", { datetime: date.toISOString(), title: `${value.replace(/\.\d+Z$/, "").replace(/Z$/, "")} UTC` },
    date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }));
}

function urlCell(value) {
  return /^https?:\/\//i.test(value) ? el("a", { href: value, target: "_blank", rel: "noopener noreferrer" }, shorten(value)) : shorten(value);
}

export const fileToken = async () => (await api("POST", "files/token")).token;

const fileUrl = (name, record, collection, query) => `../api/files/${[collection.name, record.id, name].map(encodeURIComponent).join("/")}${toQuery(query)}`;

export function fileLink(text, name, f, record, collection, query) {
  return el("a", {
    href: fileUrl(name, record, collection, query), target: "_blank", rel: "noopener noreferrer", title: name,
    // a token only lasts a few minutes, so the link gets a new one when it's used
    click: f.protected && (async (event) => {
      event.preventDefault();
      try {
        window.open(fileUrl(name, record, collection, { ...query, token: await fileToken() }), "_blank", "noopener,noreferrer");
      } catch (error) {
        message(error.message);
      }
    }),
  }, text);
}

function fileCell(name, f, record, collection, token) {
  const link = fileLink(name, name, f, record, collection, { token });
  if (IMAGE.test(name)) {
    const image = el("img", {
      src: fileUrl(name, record, collection, { thumb: "100x100", token }), alt: name, width: 32, height: 32,
      loading: f.protected ? "eager" : "lazy", // later, the token would be too old
      error: () => link.replaceChildren(name),
    });
    link.replaceChildren(image);
  }
  return link;
}

/** The collections that the relations among `fields` lead to, by id. */
export async function relatedCollections(fields) {
  const ids = new Set(fields.filter((f) => f.type === "relation").map((f) => f.collectionId));
  return new Map(await Promise.all([...ids].map(async (id) => [id, await api("GET", `collections/${encodeURIComponent(id)}`)])));
}

export const labelFields = (collection) => {
  const chosen = collection.fields.filter((f) => f.presentable && !["password", "file", "json", "geoPoint"].includes(f.type));
  return (chosen.length ? chosen : collection.fields.filter((f) => f.name === LABELS.find((name) => collection.fields.some((o) => o.name === name)))).map((f) => f.name);
};

export const labelOf = (record, collection) => labelFields(collection).map((name) => record[name]).filter((v) => v || v === 0).join(" ") || record.id;

function relationCell(id, f, record, related) {
  const target = related.get(f.collectionId);
  if (!target) return id;
  const linked = asList(record.expand?.[f.name]).find((r) => r.id === id);
  return el("a", { href: listAddress(target.name, { filter: `id = "${id}"` }), title: id }, shorten(linked ? labelOf(linked, target) : id));
}

/** What a cell shows: a list of nodes and texts. */
export function cell(f, record, { collection, related, token }) {
  const value = record[f.name];
  if (f.type === "json") return [value == null ? empty() : el("code", {}, shorten(JSON.stringify(value)))];
  if (f.type === "bool") return [String(Boolean(value))];
  if (f.type === "number") return [String(value)];
  if (f.type === "geoPoint") return [value ? el("span", { title: "Latitude, longitude" }, `${value.lat}, ${value.lon}`) : empty()];
  const items = asList(value);
  if (!items.length) return [empty()];
  switch (f.type) {
    case "date": case "autodate": return [dateCell(value)];
    case "url": return [urlCell(value)];
    case "select": return items.map((item) => el("span", { class: "tag" }, item));
    case "relation": return some(items, (id) => relationCell(id, f, record, related));
    case "file": return some(items, (name) => fileCell(name, f, record, collection, token));
    default: return [shorten(String(value))];
  }
}

// --- the filter ------------------------------------------------------------------------------

/** What is wrong with a filter that the server refused. It only says that something is, so look for unknown names here. */
function filterProblem(filter, { collection, related }) {
  const names = (c) => c.fields.filter((f) => f.type !== "password").map((f) => f.name).join(", ");
  const code = filter.replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g, '""').replace(/\/\/.*$/gm, "");
  if (/["']/.test(code.replaceAll('""', ""))) return "A quote is never closed.";
  for (const [, name, call] of code.matchAll(/(?<![\w.:@"])([A-Za-z_][\w.]*)(?::\w+)?(\s*\()?/g)) {
    if (call || /^(true|false|null)$/i.test(name)) continue;
    const [first, second] = name.split(".");
    if (first.includes("_via_")) continue;
    const known = collection.fields.find((f) => f.name === first);
    if (!known) return `${collection.name} has no field "${first}". Its fields are ${names(collection)}. Text needs quotes.`;
    const target = known.type === "relation" && second && related.get(known.collectionId);
    if (target && !second.includes("_via_") && !target.fields.some((f) => f.name === second)) {
      return `${target.name} has no field "${second}". Its fields are ${names(target)}.`;
    }
  }
  return 'The server can\'t use this filter. It should look like title ~ "news" && views > 10. A filter that takes too long is refused, too.';
}

// --- the page --------------------------------------------------------------------------------

const count = (n) => `${n.toLocaleString("en")} ${n === 1 ? "record" : "records"}`;

export async function recordsPage(view, name, query) {
  const collection = await api("GET", `collections/${encodeURIComponent(name)}`);
  const path = `collections/${encodeURIComponent(collection.name)}/records`;
  const columns = collection.fields.filter((f) => f.type !== "password" && !(collection.type === "auth" && f.name === "tokenKey"));
  const relations = columns.filter((f) => f.type === "relation");
  const related = await relatedCollections(columns);
  const readOnly = collection.type === "view";
  const newRecord = () => el("a", { href: `#/collections/${encodeURIComponent(collection.name)}/new-record` }, "New record");

  // only what the table shows. The text of an editor field comes without its HTML
  const wanted = [
    ...columns.map((f) => (f.type === "editor" ? `${f.name}:excerpt(${MAX_TEXT},true)` : f.name)),
    ...relations.flatMap((f) => ["id", ...labelFields(related.get(f.collectionId))].map((label) => `expand.${f.name}.${label}`)),
  ].join(",");

  const sortable = (f) => !UNSORTABLE.includes(f.type);
  const state = { page: Math.max(1, Math.trunc(Number(query.get("page"))) || 1), sort: query.get("sort") ?? "", filter: query.get("filter") ?? "" };
  if (!columns.some((f) => sortable(f) && f.name === state.sort.replace(/^-/, ""))) state.sort = "";
  const shown = () => ({ page: state.page > 1 ? state.page : "", sort: state.sort, filter: state.filter });
  const selected = new Set();
  let ids = [], total = null, turn = 0;

  const example = (columns.find((f) => ["text", "editor", "email"].includes(f.type) && f.name !== "id") ?? columns[0]).name;
  const request = el("span");
  const filterForm = form(({ filter }) => { go({ filter: filter.trim(), page: 1 }); },
    field("Filter", { name: "filter", type: "search", value: state.filter, placeholder: `${example} ~ "news"`, autocomplete: "off", autocapitalize: "off", spellcheck: "false" }),
    el("button", {}, "Filter"));
  filterForm.className = "filter";

  const all = el("input", { type: "checkbox", "aria-label": "Select all records on this page", change: () => {
    for (const id of ids) all.checked ? selected.add(id) : selected.delete(id);
    showSelection();
  } });
  const heads = columns.map((f) => {
    const title = f.hidden ? "Hidden: only superusers see this field" : null;
    if (!sortable(f)) return el("th", { scope: "col", title }, f.name);
    return el("th", { scope: "col", title, class: f.type === "number" && "number" }, el("button", { type: "button", class: "link", click: () => sortBy(f.name) }, f.name));
  });
  const body = el("tbody");
  const table = el("div", { class: "table", role: "region", "aria-label": `Records of ${collection.name}`, tabindex: "0" },
    el("table", {}, el("thead", {}, el("tr", {}, ...(readOnly ? [] : [el("th", { class: "pick" }, all)]), ...heads)), body));
  const note = el("div", { class: "note" });

  const selection = el("div", { class: "selection", hidden: true });
  const selectedCount = el("span", { role: "status" });
  const deleteButton = el("button", { type: "button", class: "danger", click: deleteSelected }, "Delete");
  selection.append(selectedCount, deleteButton);

  const range = el("span", { role: "status", class: "muted" });
  // aria-disabled instead of disabled, because a disabled button loses the keyboard's focus
  const turnPage = (step) => (event) => { if (event.currentTarget.ariaDisabled !== "true") go({ page: state.page + step }); };
  const previous = el("button", { type: "button", click: turnPage(-1) }, "Previous");
  const next = el("button", { type: "button", click: turnPage(1) }, "Next");
  const pages = el("div", { class: "buttons" }, previous, next);

  view.append(
    el("header", { class: "request" }, el("strong", {}, "GET"), " ", request),
    el("div", { class: "heading" }, el("h1", {}, collection.name), el("div", { class: "links" },
      ...(readOnly ? [] : [newRecord()]), el("a", { href: `#/collections/${encodeURIComponent(collection.name)}/edit` }, "Fields and indexes"))), filterForm, selection, note, table,
    el("div", { class: "pager" }, range, pages));

  function sortBy(column) {
    const following = { [column]: `-${column}`, [`-${column}`]: "" }; // up, down, and back to the newest first
    go({ sort: following[state.sort] ?? column, page: 1 });
  }

  /** Change the address without leaving the page, so that the focus stays where it is. */
  function go(change) {
    const before = listAddress(collection.name, shown());
    Object.assign(state, change);
    const after = listAddress(collection.name, shown());
    if (after !== before) history.pushState(null, "", after);
    return load();
  }

  function showSelection() {
    all.checked = ids.length > 0 && selected.size === ids.length;
    all.indeterminate = selected.size > 0 && !all.checked;
    for (const row of body.rows) {
      const box = row.querySelector("input");
      if (box) box.checked = selected.has(box.value);
    }
    selection.hidden = !selected.size;
    selectedCount.textContent = `${count(selected.size)} selected`;
  }

  function showPager() {
    const first = (state.page - 1) * PER_PAGE;
    if (!ids.length) range.textContent = "";
    else if (total !== null && total <= PER_PAGE) range.textContent = count(total);
    else range.textContent = `${(first + 1).toLocaleString("en")}–${(first + ids.length).toLocaleString("en")}${total === null ? "" : ` of ${count(total)}`}`;
    previous.ariaDisabled = String(state.page <= 1);
    const more = total === null ? ids.length === PER_PAGE : first + PER_PAGE < total;
    next.ariaDisabled = String(!more);
    pages.hidden = state.page <= 1 && !more;
  }

  function showNothing() {
    if (state.filter) note.append(el("p", {}, "No records match this filter."), el("button", { type: "button", click: () => { filterForm.elements.filter.value = ""; go({ filter: "", page: 1 }); } }, "Clear the filter"));
    else if (state.page === 1) note.append(el("p", {}, readOnly ? "This view has no records." : "No records yet."), ...(readOnly ? [] : [newRecord()]));
  }

  async function load() {
    const mine = ++turn; // a slow answer must not replace a newer one
    selected.clear();
    clearErrors(filterForm);
    request.textContent = `/api/${path}${toQuery(shown())}`;
    heads.forEach((head, i) => {
      const name = columns[i].name;
      if (state.sort.replace(/^-/, "") === name) head.setAttribute("aria-sort", state.sort.startsWith("-") ? "descending" : "ascending");
      else head.removeAttribute("aria-sort");
    });
    table.ariaBusy = "true";

    let items, token = "", problem = null;
    try {
      ({ items } = await api("GET", `${path}${toQuery({
        page: state.page, perPage: PER_PAGE, skipTotal: 1, filter: state.filter, fields: wanted, expand: relations.map((f) => f.name).join(","),
        sort: state.sort || (readOnly ? "" : "-@rowid"), // the newest first, which needs no index
      })}`));
      if (items.length && columns.some((f) => f.protected && items.some((r) => asList(r[f.name]).length))) token = await fileToken();
    } catch (error) {
      problem = error;
      items = [];
    }
    if (mine !== turn) return;

    ids = items.map((r) => r.id);
    total = null;
    body.replaceChildren(...items.map((record) => el("tr", {},
      ...(readOnly ? [] : [el("td", { class: "pick" }, el("input", { type: "checkbox", value: record.id, "aria-label": `Select ${record.id}`, change: (event) => {
        event.target.checked ? selected.add(record.id) : selected.delete(record.id);
        showSelection();
      } }))]),
      ...columns.map((f) => el("td", { class: f.type === "number" ? "number" : isMultiple(f) || f.type === "file" ? "items" : null }, el("div", {},
        ...(f.name === "id" ? [el("a", { href: recordAddress(collection.name, record.id) }, record.id)] : cell(f, record, { collection, related, token }))))))));
    note.replaceChildren();
    table.hidden = !items.length;
    table.ariaBusy = "false";
    showSelection();
    showPager();

    if (problem) {
      if (problem instanceof ApiError && problem.status === 400 && state.filter) {
        showErrors(filterForm, { message: problem.message, data: { filter: { message: filterProblem(state.filter, { collection, related }) } } });
      } else {
        note.append(el("p", { class: "error", role: "alert" }, problem.message), el("button", { type: "button", click: load }, "Try again"));
      }
      return;
    }
    if (!items.length) showNothing();

    // a request of its own, because counting can take long in a big collection and the rows don't need it
    const showTotal = async () => {
      let answer;
      try {
        answer = await api("GET", `${path}${toQuery({ perPage: 1, fields: "id", filter: state.filter })}`);
      } catch {
        return; // the list works without it
      }
      if (mine !== turn) return;
      total = answer.totalItems;
      const last = Math.max(1, Math.ceil(total / PER_PAGE));
      if (state.page > last) { // e.g. after everything on the last page was deleted
        state.page = last;
        history.replaceState(null, "", listAddress(collection.name, shown()));
        return load();
      }
      showPager();
    };
    if (items.length || state.page > 1) showTotal();
  }

  async function deleteSelected() {
    const chosen = [...selected];
    const what = count(chosen.length);
    const sure = await confirmDialog(`Delete ${what}?`, `Delete ${what}`, "Cancel",
      `This deletes ${what} from ${collection.name}, with their files. Records that point to them are changed, or deleted too if their relation says so. This can't be undone.`);
    if (!sure) return;
    const failed = [];
    let done = 0;
    selection.ariaBusy = "true";
    deleteButton.disabled = true;
    for (const id of chosen) { // one by one: the batch API is off by default
      try {
        await api("DELETE", `${path}/${encodeURIComponent(id)}`);
        done++;
      } catch (error) {
        if (error.status === 404) { // gone already, e.g. because it pointed to one deleted before it
          done++;
          continue;
        }
        failed.push([id, error.message]);
        if (error.status !== 400) break; // no connection or no login: the others would fail as well
      }
    }
    selection.ariaBusy = "false";
    deleteButton.disabled = false;
    if (!view.isConnected) return;
    if (done) message(`Deleted ${count(done)}.`);
    await load();
    if (failed.length) {
      note.prepend(el("div", { class: "error", role: "alert" }, el("p", {}, `${count(chosen.length - done)} could not be deleted.`),
        el("ul", {}, ...failed.map(([id, reason]) => el("li", {}, `${id}: ${reason}`)))));
    }
    filterForm.elements.filter.focus(); // the delete button is gone
  }

  await load();
}
