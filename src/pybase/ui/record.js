// The form of a record: create, change and delete it. Only the fields that were changed are sent.
import { api } from "./api.js";
import { plural } from "./collection.js";
import { confirmDialog, el, field, form, message } from "./dom.js";
import { button, jsonView, same } from "./inputs.js";
import { asList, cell, fileLink, fileToken, isMultiple, labelFields, labelOf, listAddress, recordAddress, relatedCollections, toQuery } from "./records.js";

const FOUND = 20; // records in the list of a relation
const BLANK = { number: 0, bool: false, json: null, geoPoint: { lon: 0, lat: 0 } }; // the types whose empty value isn't ""
const FIRST = ["id", "email", "emailVisibility", "verified", "password"]; // of an account

const blank = (f) => (isMultiple(f) ? [] : f.type in BLANK ? BLANK[f.type] : "");
const fileSize = (bytes) => (bytes < 1e6 ? `${Math.ceil(bytes / 1e3)} KB` : `${(bytes / 1e6).toFixed(1)} MB`);

// The changes that aren't saved: {address, changes, labels}, or null. They outlive a login that has ended.
let unsaved = null;
window.addEventListener("beforeunload", (event) => { if (unsaved) event.preventDefault(); });

/** Ask before unsaved changes are lost. If the answer is no, the address becomes the one of the form again. */
export async function mayLeave() {
  if (!unsaved) return true;
  const { address, changes } = unsaved;
  const names = [...changes.keys()].filter((name) => name !== "passwordConfirm").join(", ");
  if (await confirmDialog("Leave without saving?", "Discard changes", "Keep editing", `Your changes will be lost: ${names || "password"}.`)) {
    unsaved = null;
    return true;
  }
  if (location.hash !== address) history.pushState(null, "", address);
  return false;
}

/** JSON.parse, but a whole number that is too large for JavaScript keeps its digits. An older browser rounds it. */
const parseExact = (text) => JSON.parse(text, (key, value, context) => (
  typeof value === "number" && !Number.isSafeInteger(value) && JSON.rawJSON && /^-?\d+$/.test(context?.source) ? JSON.rawJSON(context.source) : value));

/** A date of the API as the value of a datetime-local input, which has no time zone. */
function toLocal(value) {
  const date = new Date(value.replace(" ", "T"));
  return Number.isNaN(date.getTime()) ? "" : new Date(date - date.getTimezoneOffset() * 60_000).toISOString().slice(0, -1);
}

function describe(f, related) {
  const words = [f.type === "relation" ? `relation to ${related.get(f.collectionId).name}` : f.type];
  if (f.type === "date") words.push("your local time");
  if (isMultiple(f)) words.push(`up to ${f.maxSelect}`);
  if (f.required && !f.autogeneratePattern) words.push("required");
  if (f.hidden && f.type !== "password") words.push("hidden");
  return words.join(", ");
}

function reopen(address) {
  history.replaceState(null, "", address);
  window.dispatchEvent(new HashChangeEvent("hashchange"));
}

export const newRecordPage = (view, name) => recordPage(view, name, null);

export async function recordPage(view, name, id) {
  const isNew = id === null;
  const collection = await api("GET", `collections/${encodeURIComponent(name)}`);
  const readOnly = collection.type === "view";
  const isAuth = collection.type === "auth";
  const path = `collections/${encodeURIComponent(collection.name)}/records${isNew ? "" : `/${encodeURIComponent(id)}`}`;
  const related = await relatedCollections(collection.fields);
  const expand = collection.fields.filter((f) => f.type === "relation").map((f) => f.name).join(",");
  const record = isNew ? {} : await api("GET", `${path}${toQuery({ expand })}`, undefined, { parse: (text) => {
    const answer = JSON.parse(text), exact = parseExact(text);
    for (const f of collection.fields) if (f.type === "json" && f.name in answer) answer[f.name] = exact[f.name];
    return answer;
  } });
  if (isNew && readOnly) throw new Error(`${collection.name} is a view, so it has no records of its own.`);

  const fields = collection.fields.filter((f) => !(isAuth && f.name === "tokenKey") && !(isNew ? f.type === "autodate" : f.primaryKey && !readOnly));
  if (isAuth) fields.sort((a, b) => (FIRST.indexOf(a.name) + 1 || 99) - (FIRST.indexOf(b.name) + 1 || 99));
  const stored = Object.fromEntries(fields.map((f) => [f.name, record[f.name] ?? blank(f)]));
  const token = fields.some((f) => f.protected && asList(stored[f.name]).length) ? await fileToken() : "";

  const address = location.hash;
  const draft = unsaved?.address === address ? unsaved : { address, changes: new Map(), labels: new Map() };
  const { changes, labels } = draft; // labels: the names of related records, by id
  for (const linked of Object.values(record.expand ?? {}).flat()) labels.set(linked.id, labelOf(linked, related.get(linked.collectionId)));

  const valueOf = (f) => (changes.has(f.name) ? changes.get(f.name) : stored[f.name]);
  const marks = new Map(); // the name of a field -> a function that shows whether it's changed

  function set(name, value, changed = !same(value, stored[name])) {
    if (changed) changes.set(name, value);
    else changes.delete(name);
    unsaved = changes.size ? draft : null;
    marks.get(name)?.();
    drawChanges();
  }

  // --- the inputs. Each has the name of its field, so that form() puts the errors of the API next to it ---

  /** Several elements that belong to one field. */
  const group = (f, ...children) => el("fieldset", { name: f.name, tabindex: -1 }, ...children);

  function checkboxes(f) {
    const options = new Set([...f.values, ...asList(valueOf(f))]);
    return group(f, ...[...options].map((option) => {
      const node = field(option, { type: "checkbox", checked: asList(valueOf(f)).includes(option), change: (event) => {
        const others = asList(valueOf(f)).filter((o) => o !== option);
        set(f.name, event.target.checked ? [...others, option] : others);
      } });
      node.classList.add("check");
      return node;
    }));
  }

  function place(f) {
    const part = (key, label) => field(label, {
      type: "number", step: "any", value: isNew && !changes.has(f.name) ? "" : valueOf(f)[key],
      input: (event) => set(f.name, { ...valueOf(f), [key]: event.target.valueAsNumber || 0 }),
    });
    return group(f, part("lat", "Latitude"), part("lon", "Longitude"));
  }

  function files(f) {
    const list = el("ul", {});
    const change = (items) => {
      set(f.name, items, items.some((item) => item instanceof File) || items.length !== asList(stored[f.name]).length);
      draw();
    };
    const picker = el("input", { type: "file", hidden: true, multiple: isMultiple(f), accept: f.mimeTypes?.join(","), "aria-label": `Files for ${f.name}`, change: () => {
      change([...(isMultiple(f) ? asList(valueOf(f)) : []), ...picker.files]);
      picker.value = ""; // so that the same file can be chosen again
    } });
    const add = button("", () => picker.click());
    function draw() {
      const items = asList(valueOf(f));
      add.textContent = isMultiple(f) ? "Add files" : items.length ? "Replace file" : "Choose file";
      list.replaceChildren(...items.map((item) => {
        const isUpload = item instanceof File;
        const title = isUpload ? item.name : item;
        return el("li", {},
          ...(isUpload ? [el("span", {}, `${title}, ${fileSize(item.size)}`)] : [
            ...cell({ ...f, maxSelect: 1 }, { ...record, [f.name]: item }, { collection, related, token }),
            fileLink("Download", item, f, record, collection, { download: 1 })]),
          button("Remove", () => { change(items.filter((other) => other !== item)); add.focus(); }, { class: "link", "aria-label": `Remove ${title}` }));
      }));
    }
    draw();
    return group(f, list, add, picker);
  }

  function relation(f) {
    const target = related.get(f.collectionId);
    const many = isMultiple(f);
    const list = el("ul", {});
    const found = el("ul", { class: "found" });
    const note = el("p", { class: "muted", role: "status" });
    let turn = 0, timer;

    const change = (ids) => { set(f.name, many ? ids : ids.at(-1) ?? ""); draw(); };
    const search = el("input", {
      type: "search", placeholder: `Search ${target.name}`, "aria-label": `Search ${target.name}`, autocomplete: "off", spellcheck: "false",
      input: () => { clearTimeout(timer); timer = setTimeout(find, 200); },
      keydown: (event) => {
        if (event.key === "Enter") event.preventDefault(); // it would save the record
        if (event.key === "Escape" && !search.value) open(false);
      },
    });
    const finder = el("div", { class: "finder", hidden: true }, search, found, note);
    const toggle = button("", () => open(finder.hidden), { "aria-expanded": "false" });

    function open(yes) {
      finder.hidden = !yes;
      toggle.ariaExpanded = String(yes);
      draw();
      (yes ? search : toggle).focus();
      if (yes) find();
    }

    async function find() {
      const mine = ++turn; // a slow answer must not replace a newer one
      const text = search.value.trim().replace(/[\\"]/g, "\\$&");
      const names = [...new Set(["id", ...labelFields(target)])];
      let items;
      try {
        ({ items } = await api("GET", `collections/${encodeURIComponent(target.name)}/records${toQuery({
          perPage: FOUND, skipTotal: 1, fields: names.join(","), sort: target.type === "view" ? "" : "-@rowid",
          filter: text && names.map((n) => `${n} ~ "${text}"`).join(" || "),
        })}`));
      } catch (error) {
        if (mine === turn) note.textContent = error.message;
        return;
      }
      if (mine !== turn) return;
      note.textContent = !items.length ? "No record found." : items.length === FOUND ? `Only the first ${FOUND} are shown. Search to find others.` : "";
      found.replaceChildren(...items.map((item) => {
        const label = labelOf(item, target);
        return el("li", {}, button(label, () => {
          labels.set(item.id, label);
          const ids = asList(valueOf(f));
          if (!many) {
            change([item.id]);
            open(false);
          } else {
            change(ids.includes(item.id) ? ids.filter((other) => other !== item.id) : [...ids, item.id]);
          }
        }, { value: item.id }));
      }));
      for (const node of found.querySelectorAll("button")) if (node.textContent !== node.value) node.append(el("code", {}, node.value));
      draw();
    }

    function draw() {
      const ids = asList(valueOf(f));
      toggle.textContent = !finder.hidden ? "Close" : many ? "Add" : ids.length ? "Change" : "Choose";
      list.replaceChildren(...ids.map((linked) => {
        const label = labels.get(linked) ?? linked;
        return el("li", {}, el("a", { href: recordAddress(target.name, linked), title: linked }, label),
          button("Remove", () => { change(ids.filter((other) => other !== linked)); toggle.focus(); }, { class: "link", "aria-label": `Remove ${label}` }));
      }));
      for (const node of found.querySelectorAll("button")) node.ariaPressed = String(ids.includes(node.value));
    }
    draw();
    return group(f, list, toggle, finder);
  }

  /** The input of a field, and what follows it. */
  function inputs(f) {
    const value = valueOf(f);
    const common = { name: f.name, autocomplete: "off", input: (event) => set(f.name, event.target.value) };
    const code = { ...common, class: "code", spellcheck: "false" };
    const placeholder = isNew && f.autogeneratePattern ? "Filled in if empty" : null;
    switch (f.type) {
      case "text": return [f.primaryKey ? el("input", { ...code, value, placeholder }) : el("textarea", { ...common, rows: 1, placeholder }, value)];
      case "email": case "url": return [el("input", { ...common, value, inputmode: f.type, autocapitalize: "off", spellcheck: "false" })];
      case "editor": return [el("textarea", { ...code, rows: 6 }, value)];
      case "number": return [el("input", {
        ...common, type: "number", step: "any", value: isNew && !changes.has(f.name) ? "" : value, input: (event) => set(f.name, event.target.valueAsNumber || 0),
      })];
      case "bool": return [el("input", { name: f.name, type: "checkbox", checked: value, change: (event) => set(f.name, event.target.checked) })];
      case "date": {
        const local = toLocal(value);
        return [el("input", {
          ...common, type: "datetime-local", step: /\.\d*[1-9]/.test(local) ? 0.001 : 1, value: local,
          input: (event) => set(f.name, event.target.value && new Date(event.target.value).toISOString().replace("T", " ")),
        })];
      }
      case "json": return [el("textarea", { ...code, rows: 4, input: (event) => {
        const text = event.target.value; // kept as it is, because it may not be valid yet
        let changed = true;
        try {
          changed = !same(text.trim() ? parseExact(text) : null, stored[f.name]);
        } catch { /* save() says what is wrong */ }
        set(f.name, text, changed);
      } }, changes.has(f.name) ? value : value === null ? "" : JSON.stringify(value, null, 2))];
      case "password": {
        const secret = { ...common, type: "password", autocomplete: "new-password", placeholder: isNew ? null : "unchanged" };
        if (!isAuth || f.name !== "password") return [el("input", { ...secret, value })];
        return [el("input", { ...secret, value }), field("Repeat the password", {
          ...secret, name: "passwordConfirm", value: changes.get("passwordConfirm") ?? "",
          input: (event) => set("passwordConfirm", event.target.value, event.target.value !== ""),
        })];
      }
      case "geoPoint": return [place(f)];
      case "file": return [files(f)];
      case "relation": return [relation(f)];
      case "select": {
        if (isMultiple(f)) return [checkboxes(f)];
        const options = new Set(["", ...f.values, value]);
        return [el("select", common, ...[...options].map((option) => el("option", { value: option, selected: option === value }, option || "None")))];
      }
    }
    throw new Error(`This page can't show the field ${f.name} of the type ${f.type}.`);
  }

  function drawRow(f) {
    const node = el("div", { class: "row" });
    const draw = () => {
      const key = `value-${f.name}`;
      const fixed = readOnly || f.type === "autodate";
      const [input, ...rest] = fixed ? [el("div", { class: "fixed" }, ...cell(f, record, { collection, related, token }))] : inputs(f);
      input.id = key;
      if (f.help && !fixed) input.setAttribute("aria-description", f.help);
      const isLabel = !fixed && input.tagName !== "FIELDSET";
      const label = el(isLabel ? "label" : "span", isLabel ? { for: key } : { id: `label-${f.name}` }, f.name);
      if (!isLabel && !fixed) input.setAttribute("aria-labelledby", label.id);
      const was = el("div", { class: "was" });
      node.replaceChildren(
        el("div", { class: "name" }, label, el("small", { class: "muted" }, describe(f, related))),
        el("div", { class: "value" }, input, ...rest, ...(f.help ? [el("small", { class: "muted" }, f.help)] : []), was));

      const mark = () => {
        const changed = !isNew && changes.has(f.name);
        if (changed === node.classList.contains("changed")) return;
        node.classList.toggle("changed", changed);
        was.replaceChildren(...(changed ? [
          ...(f.type === "password" ? [] : [el("span", {}, "was ", ...cell(f, record, { collection, related, token }))]),
          button("Undo", () => {
            if (isAuth && f.name === "password") changes.delete("passwordConfirm");
            set(f.name, stored[f.name], false);
            draw();
            node.querySelector("input, textarea, select, button").focus();
          }, { class: "link", "aria-label": `Undo the change of ${f.name}` })] : []));
      };
      node.classList.remove("changed");
      marks.set(f.name, mark);
      mark();
    };
    draw();
    return node;
  }

  // --- saving ---

  /** What a save sends: {data, uploads: [[key, file]], problems: {field: {message}}}. */
  function body() {
    const data = {}, uploads = [], problems = {};
    for (const [key, value] of changes) {
      const f = fields.find((other) => other.name === key);
      if (f?.type === "file") { // "-" and "+" change the list on the server, so files that others add in the meantime stay
        const removed = asList(stored[key]).filter((item) => !value.includes(item));
        if (removed.length) data[`${key}-`] = removed;
        uploads.push(...value.filter((item) => item instanceof File).map((file) => [`${key}+`, file]));
      } else if (f?.type === "json") {
        try {
          const parsed = value.trim() ? parseExact(value) : null;
          data[key] = typeof parsed === "string" ? JSON.stringify(parsed) : parsed; // the API reads a text as JSON if it can: "1" would become 1
        } catch (error) {
          data[key] = value;
          problems[key] = { message: `This is not valid JSON. ${error.message}` };
        }
      } else {
        data[key] = value;
      }
    }
    return { data, uploads, problems };
  }

  async function save() {
    if (!isNew && !changes.size) return message("There is nothing to save.");
    const { data, uploads, problems } = body();
    if (Object.keys(problems).length) throw Object.assign(new Error("Not saved."), { data: problems });
    let sent = data;
    if (uploads.length) {
      sent = new FormData();
      sent.append("@jsonPayload", JSON.stringify(data));
      for (const [key, file] of uploads) sent.append(key, file);
    }
    const focused = document.activeElement;
    let saved;
    parts.inert = true; // the page is loaded again after saving, so what is typed until then would be lost
    try {
      saved = await api(isNew ? "POST" : "PATCH", path, sent);
    } catch (error) {
      parts.inert = false;
      focused.focus(); // form() moves it to the first error, if there is one
      throw error;
    }
    if (unsaved === draft) unsaved = null;
    message(isNew ? `Created ${saved.id}.` : "Saved.");
    if (view.isConnected) reopen(recordAddress(collection.name, saved.id));
  }

  async function remove({ currentTarget: pressed }) {
    top.querySelector(".error")?.remove();
    const sure = await confirmDialog("Delete this record?", "Delete record", "Cancel",
      `This deletes ${id} from ${collection.name}, with its files. Records that point to it are changed, or deleted too if their relation says so. This can't be undone.`);
    if (!sure) return pressed.focus();
    try {
      await api("DELETE", path);
    } catch (error) {
      top.append(el("p", { class: "error", role: "alert" }, error.message));
      return pressed.focus();
    }
    if (unsaved === draft) unsaved = null;
    message(`Deleted ${id}.`);
    if (view.isConnected) reopen(listAddress(collection.name));
  }

  // --- the page ---

  const top = el("div", { class: "top" }, el("div", { class: "title" },
    el("h1", {}, isNew ? "New record" : readOnly ? "Record" : "Edit record"),
    el("a", { href: listAddress(collection.name) }, `Back to ${collection.name}`),
    ...(isNew || readOnly ? [] : [el("div", { class: "buttons" }, button("Delete", remove, { class: "risky" }))])));
  const changesNode = el("aside", { "aria-label": "What will be sent" });
  const saveButton = el("button", { class: "primary" });

  function drawChanges() {
    const { data, uploads } = body();
    for (const key of Object.keys(data)) if (key === "passwordConfirm" || fields.find((f) => f.name === key)?.type === "password") data[key] = "(hidden)";
    for (const [key, file] of uploads) (data[key] ??= []).push(`${file.name}, ${fileSize(file.size)}`);
    const count = changes.size - (changes.has("passwordConfirm") ? 1 : 0);
    saveButton.textContent = isNew ? "Create record" : count ? `Save ${plural(count, "change")}` : "Save";
    changesNode.replaceChildren(
      el("h2", {}, "What will be sent"),
      changes.size ? jsonView(data) : el("p", { class: "muted" }, "Nothing yet."),
      ...(isNew ? [] : [el("p", {}, "Only changed fields are sent. If someone else edits another field in the meantime, their change stays.")]));
  }

  const parts = el("div", { class: "parts" }, top, ...fields.map(drawRow));
  const node = readOnly ? el("div", {}, parts) : form(save, parts, el("div", { class: "side" }, changesNode,
    el("div", { class: "buttons save" }, saveButton, button("Discard", () => { unsaved = null; reopen(address); }))));
  node.className = `collection record${readOnly ? " read-only" : ""}`;
  drawChanges();
  view.append(el("header", { class: "request" }, readOnly ? el("strong", {}, "GET") : el("strong", { class: "write" }, isNew ? "POST" : "PATCH"), ` /api/${path}`), node);
}
