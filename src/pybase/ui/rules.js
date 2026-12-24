// API rules: who may do what. A rule is null (only superusers), "" (everyone) or a filter.
import { el, field } from "./dom.js";
import { select } from "./inputs.js";

const RULES = {
  listRule: ["Who can list records", "Records that don't match a filter are left out of the list."],
  viewRule: ["Who can view a record", "If a filter doesn't match, the answer is 404, as if the record didn't exist."],
  createRule: ["Who can create records", "If a filter doesn't match, the answer is 400. @request.body has what is being sent."],
  updateRule: ["Who can change records", "If a filter doesn't match, the answer is 404. @request.body has what is being sent."],
  deleteRule: ["Who can delete records", "If a filter doesn't match, the answer is 404."],
};
const CHOICES = [["null", "Only superusers"], ["", "Everyone, also guests"]];

const VIEW_RULES = ["listRule", "viewRule"];

/**
 * One rule, with the filter once one is chosen. `opened` holds the rules that are being written, because the draft only
 * changes when a filter has been typed. Call `changed()` after a change of the draft, and `redraw(name)` to draw it again.
 */
export function ruleInput({ draft, opened, key, label, note, choices, locked = false, changed, redraw, placeholder = "" }) {
  const writing = draft[key] || opened.has(key);
  const node = el("div", { class: "rule" },
    select(label, [...choices, ["filter", "Whoever matches a filter"]], writing ? "filter" : String(draft[key]), (choice) => {
      if (choice === "filter") opened.add(key);
      else {
        opened.delete(key);
        draft[key] = choice === "null" ? null : "";
      }
      redraw(choice === "filter" ? key : `${key}-choice`);
    }, { name: `${key}-choice`, disabled: locked }));
  if (writing) {
    node.append(field("Filter", {
      name: key, value: draft[key] ?? "", required: true, disabled: locked, class: "code", placeholder,
      autocomplete: "off", autocapitalize: "off", spellcheck: "false",
      input: (event) => { opened.add(key); draft[key] = event.target.value; changed(); },
    }));
  }
  node.append(el("small", { class: "muted" }, note));
  return node;
}

/** The rules of a collection, as a part of the form in collection.js. */
export function apiRules({ state, changed, redraw }) {
  const { draft } = state;
  const locked = draft.name === "_superusers" && draft.system;
  const opened = (state.opened ??= new Set());
  return [
    el("h2", {}, "API rules"),
    el("p", { class: "muted" }, locked
      ? "Only superusers can use this collection. This can't be changed."
      : "They decide what the API allows for everyone but superusers, who may always do everything. A filter is written like a search, for example owner = @request.auth.id."),
    ...(draft.type === "view" ? VIEW_RULES : Object.keys(RULES)).map((key) => {
      const node = ruleInput({
        draft, opened, key, label: RULES[key][0], note: RULES[key][1], choices: CHOICES, locked, changed, redraw, placeholder: "owner = @request.auth.id",
      });
      node.classList.toggle("everyone", draft[key] === "" && !opened.has(key));
      return node;
    }),
  ];
}

/** What changes for the rules, in words. Opening something to everyone is said in so many words. */
export function ruleChanges(draft, stored) {
  const changes = [];
  for (const [key, [label]] of Object.entries(RULES)) {
    if (draft[key] === stored[key] || !(key in draft)) continue;
    const open = draft[key] === "";
    changes.push({ title: `${label}: ${open ? "everyone" : draft[key] === null ? "only superusers" : "a filter"}`, text: open ? "Anyone on the internet can do this, without a login." : "", opens: open });
  }
  return changes;
}
