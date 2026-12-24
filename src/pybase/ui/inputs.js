// The inputs of the larger forms. Each hands its value to `change`, in the shape that the API wants.
import { el, field, message } from "./dom.js";

/** An input for one option, which is [kind, label, hint]. `change(value)` gets the value in the shape of the API. */
export function optionInput([kind, label, hint], name, value, change, { locked = false, collections = [] } = {}) {
  const common = { name, disabled: locked };
  if (kind === "check") {
    const node = field(label, { ...common, type: "checkbox", checked: value, change: (event) => change(event.target.checked) });
    node.classList.add("check");
    return node;
  }
  let node;
  if (kind === "collection") {
    node = select(label, collections.map((c) => [c.id, c.name]), value, change, { ...common, required: true });
  } else if (kind === "lines") {
    node = textarea(label, value.join("\n"), (text) => change(text.split("\n").map((line) => line.trim()).filter(Boolean)), common);
  } else if (kind === "int") {
    node = field(label, { ...common, type: "number", min: 0, step: 1, value, input: (e) => change(Math.trunc(e.target.valueAsNumber || 0)) });
  } else if (kind === "number") {
    node = field(label, {
      ...common, type: "number", step: "any", value, placeholder: "no limit",
      input: (e) => change(Number.isNaN(e.target.valueAsNumber) ? null : e.target.valueAsNumber),
    });
  } else if (kind === "date") {
    node = field(label, {
      ...common, type: "datetime-local", step: 1, value: value.slice(0, 19).replace(" ", "T"),
      input: (e) => change(e.target.value && `${e.target.value.replace("T", " ").padEnd(19, ":00")}.000Z`),
    });
  } else {
    node = field(label, { ...common, value, autocomplete: "off", spellcheck: "false", input: (event) => change(event.target.value) });
  }
  if (hint) node.append(el("small", { class: "muted" }, hint));
  return node;
}

/** `field()` with another element than an input. */
function labelled(label, control) {
  const node = field(label, {});
  const input = node.querySelector("input");
  control.id = input.id;
  input.replaceWith(control);
  return node;
}

/** Like field(), for a choice. `options` are [value, text], and `change(value)` gets the new value. */
export function select(label, options, value, change, attributes = {}) {
  const known = options.some(([key]) => key === value);
  return labelled(label, el("select", { ...attributes, change: (event) => change(event.target.value) },
    ...(known ? [] : [el("option", { value: "", selected: true }, "Choose one")]),
    ...options.map(([key, text]) => el("option", { value: key, selected: key === value }, text))));
}

/** Like field(), for a text with several lines. `change(value)` runs while typing. */
export const textarea = (label, value, change, attributes = {}) => labelled(label,
  el("textarea", { rows: 4, spellcheck: "false", ...attributes, input: (event) => change(event.target.value) }, value));

export const button = (text, click, attributes = {}) => el("button", { type: "button", ...attributes, click }, text);

export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

/** The parts of `value` that differ from `old`. The API merges objects, and replaces lists and everything else. */
export function difference(value, old) {
  const out = {};
  for (const [key, now] of Object.entries(value)) {
    if (same(now, old?.[key])) continue;
    const isObject = now && old?.[key] && typeof now === "object" && !Array.isArray(now);
    out[key] = isObject ? difference(now, old[key]) : now;
  }
  return out;
}

/** JSON with colours for the keys and texts, and without the secrets. */
export function jsonView(value) {
  const parts = JSON.stringify(value, (key, inner) => (["secret", "clientSecret", "password"].includes(key) ? "(hidden)" : inner), 2).split(/("(?:[^"\\]|\\.)*"(?::)?)/);
  return el("pre", {}, ...parts.map((part, i) => (i % 2 ? el("span", { class: part.endsWith(":") ? "json-key" : "json-text" }, part) : part)));
}

/** Copies what `text()` returns. Browsers only allow that over https and on this computer, so say when it didn't work. */
export const copyButton = (label, text) => button(label, async () => {
  try {
    await navigator.clipboard.writeText(text());
    message("Copied.");
  } catch {
    message("The browser doesn't allow copying here. Select the text instead.");
  }
});
