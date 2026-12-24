// Reading and clearing the logs. What the list shows is in the address. A message can hold anything that a visitor sent, so it's only ever text.
import { api } from "./api.js";
import { confirmDialog, el, field, form, message, showErrors } from "./dom.js";
import { button, copyButton, jsonView, optionInput } from "./inputs.js";

const PER_PAGE = 50;
const HOURS = 48; // bars of the chart
const LEVELS = { "-4": "debug", 0: "info", 4: "warning", 8: "error" };

const levelName = (level) => LEVELS[level] ?? String(level);
const levelMark = ({ level }) => el("span", { class: level >= 8 ? "level error-text" : level >= 4 ? "level warning-text" : "level muted" }, levelName(level));
const count = (n) => `${n.toLocaleString("en")} ${n === 1 ? "entry" : "entries"}`;
const reload = () => window.dispatchEvent(new HashChangeEvent("hashchange"));

/** "2026-01-31 12:00:00.000Z", some hours after an hour that is written like "2026-01-31 11". */
const hourAfter = (hour, hours = 0) => new Date(Date.parse(`${hour.replace(" ", "T")}:00:00.000Z`) + hours * 3_600_000).toISOString().replace("T", " ");

/** The filter for the API. The line breaks end a comment in the typed one. */
const both = (...parts) => parts.filter(Boolean).map((part) => `(${part}\n)`).join(" && ");

/** One bar for each of the latest hours. Choosing one shows only its entries, and choosing it again shows all. */
function chart(stats, chosen, choose) {
  const totals = new Map(stats.map(({ date, total }) => [date.slice(0, 13), total]));
  const last = stats.at(-1)?.date.slice(0, 13);
  const hours = last ? Array.from({ length: HOURS }, (_, i) => hourAfter(last, i - HOURS + 1).slice(0, 13)) : [];
  const most = Math.max(1, ...hours.map((hour) => totals.get(hour) ?? 0));
  const bars = hours.map((hour) => {
    const total = totals.get(hour) ?? 0;
    const label = `${hour}:00, ${count(total)}`;
    const bar = button("", () => choose(hour === chosen ? "" : hour), { "aria-label": label, title: label, "aria-pressed": String(hour === chosen), disabled: !total });
    const fill = el("span");
    fill.style.height = `${(total / most) * 100}%`;
    bar.append(fill);
    return bar;
  });
  return el("figure", { class: "chart" },
    el("figcaption", { class: "muted" }, `Entries per hour in UTC, at most ${most.toLocaleString("en")}. Choose a bar to see only that hour.`),
    el("div", { role: "group", "aria-label": "Entries per hour" }, ...bars),
    el("div", { class: "ends muted" }, el("span", {}, hours.length ? `${hours[0]}:00` : ""), el("span", {}, hours.length ? `${hours.at(-1)}:00` : "")));
}

export async function logsPage(view, query) {
  const typed = query.get("filter") ?? "";
  const errors = query.has("errors");
  const hour = /^\d{4}-\d\d-\d\d \d\d$/.test(query.get("hour") ?? "") ? query.get("hour") : "";
  const page = Math.max(1, Math.trunc(Number(query.get("page"))) || 1);
  const go = (changes) => {
    const values = { filter: typed, errors: errors ? "1" : "", hour, ...changes };
    const next = String(new URLSearchParams(Object.entries(values).filter(([, value]) => value)));
    const address = `#/logs${next ? `?${next}` : ""}`;
    if (address === location.hash) reload();
    else location.hash = address;
  };

  const wanted = both(typed, errors && "level >= 8");
  const shown = both(wanted, hour && `created >= "${hourAfter(hour)}" && created < "${hourAfter(hour, 1)}"`);
  const request = `logs?${new URLSearchParams({ page, perPage: PER_PAGE, sort: "-@rowid", ...(shown ? { filter: shown } : {}) })}`;

  const filterForm = form(({ filter }) => go({ filter: filter.trim() }),
    field("Filter", { name: "filter", type: "search", value: typed, placeholder: "data.status >= 500", autocomplete: "off", autocapitalize: "off", spellcheck: "false" }),
    el("button", {}, "Filter"));
  filterForm.className = "filter";
  const errorsOnly = optionInput(["check", "Only errors"], "errors", errors, (checked) => go({ errors: checked ? "1" : "" }));
  const problem = el("div");
  view.append(
    el("header", { class: "request" }, el("strong", {}, "GET"), " /api/logs"),
    el("div", { class: "heading" }, el("h1", {}, "Logs"), el("div", { class: "buttons" },
      button("Load again", reload),
      button("Delete all logs", async ({ currentTarget: pressed }) => {
        const sure = await confirmDialog("Delete all logs?", "Delete all logs", "Cancel", "All entries are deleted. Only a backup can bring them back. A new entry says who did it.");
        if (!sure) return pressed.focus();
        try {
          await api("DELETE", "logs");
        } catch (error) {
          return problem.replaceChildren(el("p", { class: "error", role: "alert" }, error.message));
        }
        if (view.isConnected) go({ filter: "", errors: "", hour: "" }); // else another page was opened in the meantime
        message("The logs are deleted.");
      }, { class: "risky" }))),
    filterForm, errorsOnly, problem);

  let answer, stats;
  try {
    [answer, stats] = await Promise.all([api("GET", request), api("GET", `logs/stats${wanted ? `?${new URLSearchParams({ filter: wanted })}` : ""}`)]);
  } catch (error) {
    if (error.status !== 400 || !typed) throw error;
    return showErrors(filterForm, { message: error.message, data: { filter: { message: "The server can't use this filter. The names are id, created, level, message, and those in data, such as data.status. Text needs quotes." } } });
  }

  const { items, totalItems, totalPages } = answer;
  const first = (page - 1) * PER_PAGE;
  view.append(
    chart(stats, hour, (chosen) => go({ hour: chosen })),
    ...(items.length ? [el("div", { class: "table", role: "region", "aria-label": "Log entries", tabindex: "0" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["Time, UTC", "Level", "Status", "Message"].map((title) => el("th", { scope: "col" }, title)))),
      el("tbody", {}, ...items.map((entry) => el("tr", {},
        el("td", { class: "time" }, entry.created.slice(0, 23)),
        el("td", {}, levelMark(entry)),
        el("td", {}, String(entry.data.status ?? "")),
        el("td", { class: "message" }, el("div", {}, el("a", { href: `#/logs/${encodeURIComponent(entry.id)}` }, entry.message || "(no message)"))))))))]
      : [el("p", {}, shown ? "No entries match." : "No entries yet. New ones can take a few seconds to appear.")]),
    el("div", { class: "pager" },
      el("span", { role: "status", class: "muted" }, items.length ? `${(first + 1).toLocaleString("en")}–${(first + items.length).toLocaleString("en")} of ${count(totalItems)}` : ""),
      el("div", { class: "buttons", hidden: totalPages <= 1 && page === 1 },
        button("Previous", () => go({ page: page > 2 ? page - 1 : "" }), { disabled: page <= 1 }),
        button("Next", () => go({ page: page + 1 }), { disabled: page >= totalPages }))));
}

export async function logPage(view, id) {
  const entry = await api("GET", `logs/${encodeURIComponent(id)}`);
  view.append(
    el("header", { class: "request" }, el("strong", {}, "GET"), ` /api/logs/${id}`),
    el("div", { class: "heading" }, el("h1", {}, entry.message || "(no message)"), el("a", { href: "#/logs" }, "All logs")),
    el("p", {}, levelMark(entry), ` at ${entry.created.slice(0, 23)} UTC`),
    jsonView(entry.data),
    el("div", { class: "buttons" }, copyButton("Copy all data", () => JSON.stringify(entry, null, 2))));
}
