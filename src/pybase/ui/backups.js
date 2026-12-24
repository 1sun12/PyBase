// Backups: make, upload, download, restore and delete them, and their schedule.
import { api } from "./api.js";
import { confirmName, el, field, form, message } from "./dom.js";
import { button, select } from "./inputs.js";

const AUTO = "@auto_pb_backup_"; // the names of scheduled backups
const SCHEDULES = [["", "Never"], ["0 2 * * *", "Every night at 02:00 UTC"], ["0 2 * * 0", "Every Sunday at 02:00 UTC"], ["0 */6 * * *", "Every 6 hours"], ["custom", "At other times"]];

function size(bytes) {
  const [divisor, unit] = [[1 << 30, "GB"], [1 << 20, "MB"], [1 << 10, "KB"]].find(([d]) => bytes >= d) ?? [1, "bytes"];
  return `${(bytes / divisor).toLocaleString("en", { maximumFractionDigits: 1 })} ${unit}`;
}

const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/**
 * Wait until the server has restarted after a restore, and return what it wrote to its logs about that: "" if it says nothing.
 * If the accounts of the backup don't include this login, api() leads to the login page. `since` is the time of the server.
 */
async function restored(since) {
  // the entry of a request has the address in its message, where a visitor can write anything
  const filter = `created >= "${since}" && data.type != "request" && (message ~ "runs with the restored data" || message ~ "the backup wasn't restored")`;
  let wasDown = false, quiet = 0;
  for (let i = 0; i < 240; i++) {
    await sleep(500);
    try {
      const { items } = await api("GET", `logs?${new URLSearchParams({ perPage: 1, sort: "-@rowid", filter })}`);
      if (items.length) return items[0].message;
      if (wasDown && ++quiet > 16) return ""; // the settings of the backup may store no logs
    } catch (error) {
      if (error.status === 401) return "";
      wasDown = true;
    }
  }
  throw new Error("The server hasn't answered for 2 minutes. Check it, and its logs.");
}

export async function backupsPage(view) {
  const [backups, settings] = await Promise.all([api("GET", "backups"), api("GET", "settings?fields=backups")]);
  // a backup can take minutes: by then, another page with unsaved input may be open
  const reload = () => { if (view.isConnected) window.dispatchEvent(new HashChangeEvent("hashchange")); };

  const actions = (key) => {
    const problem = el("span", { class: "error" });
    const act = (run) => async ({ currentTarget: pressed }) => {
      problem.textContent = "";
      try {
        await run();
      } catch (error) {
        problem.textContent = error.message;
      }
      if (pressed.isConnected) pressed.focus();
    };
    const path = `backups/${encodeURIComponent(key)}`;
    return el("div", { class: "links" },
      button("Download", act(async () => {
        // a link can't carry the login, so it gets a short-lived token
        const { token } = await api("POST", "files/token");
        const link = el("a", { href: `../api/${path}?token=${encodeURIComponent(token)}`, download: key, hidden: true });
        document.body.append(link);
        link.click();
        link.remove();
      }), { class: "link", "aria-label": `Download ${key}` }),
      button("Restore", act(async () => {
        if (!await confirmName(`Restore ${key}?`, "Replace all data", key, "All records, settings, accounts and files are replaced with those of the backup. What was saved after it was made is lost, and people may have to log in again. Make a backup first if you may want to go back.")) return;
        const since = new Date((await fetch("../api/health")).headers.get("Date") ?? Date.now()).toISOString().replace("T", " ");
        await api("POST", `${path}/restore`);
        message("The server is restarting with the backup. Leave this page open.");
        const said = await restored(since);
        if (said.includes("wasn't restored")) throw new Error(`The restore failed, and the old data is back. ${said}`);
        message("The backup is restored. Check your data.");
        window.dispatchEvent(new CustomEvent("collections")); // everything may be different now
      }), { class: "link", "aria-label": `Restore ${key}` }),
      button("Delete", act(async () => {
        if (!await confirmName(`Delete ${key}?`, "Delete backup", key, "Only a copy on another machine can bring it back.")) return;
        await api("DELETE", path);
        message(`${key} is deleted.`);
        reload();
      }), { class: "link risky", "aria-label": `Delete ${key}` }),
      problem);
  };

  const create = form(async ({ name }) => {
    await api("POST", "backups", name.trim() ? { name: name.trim() } : {});
    message("The backup is made.");
    reload();
  },
  field("Name", { name: "name", autocomplete: "off", spellcheck: "false", placeholder: "before_upgrade.zip" }),
  el("small", { class: "muted" }, "Optional. Lowercase letters, digits, _ and -, ending in .zip. It can take minutes with a lot of data."),
  el("button", { class: "primary" }, "Make a backup"));

  const upload = form(async () => {
    const [file] = upload.querySelector("input[type=file]").files;
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    await api("POST", "backups/upload", body);
    message(`${file.name} is uploaded.`);
    reload();
  },
  field("Zip file", { name: "file", type: "file", accept: ".zip,application/zip", required: true }),
  el("button", {}, "Upload the backup"));

  // --- the schedule ---
  const { cron, cronMaxKeep } = settings.backups;
  const preset = SCHEDULES.some(([value]) => value === cron) ? cron : "custom";
  const expression = field("When, as a cron expression", { name: "backups.cron", value: cron, autocomplete: "off", spellcheck: "false", placeholder: "0 2 * * *" });
  const expressionInput = expression.querySelector("input");
  const showExpression = (shown) => {
    expression.hidden = !shown;
    expressionInput.required = shown; // empty would turn the schedule off
  };
  showExpression(preset === "custom");
  const schedule = form(async ({ keep }) => {
    try {
      await api("PATCH", "settings", { backups: { cron: expressionInput.value.trim(), cronMaxKeep: Number(keep) } });
    } catch (error) {
      const { cron: bad, cronMaxKeep: tooFew } = error.data?.backups ?? {};
      error.data = { ...(bad ? { "backups.cron": bad } : {}), ...(tooFew ? { keep: tooFew } : {}) };
      throw error;
    }
    message("The schedule is saved.");
    reload();
  },
  select("Make backups", SCHEDULES, preset, (value) => {
    showExpression(value === "custom");
    if (value !== "custom") expressionInput.value = value;
  }),
  expression,
  field("How many to keep", { name: "keep", type: "number", min: 0, step: 1, required: true, value: cronMaxKeep }),
  el("small", { class: "muted" }, "0 keeps all. Older scheduled backups are deleted after a new one is made. Backups that you make yourself stay. If one fails, superusers get an email, if email is set up."),
  el("button", {}, "Save the schedule"));

  view.append(
    el("header", { class: "request" }, el("strong", {}, "GET"), " /api/backups"),
    el("h1", {}, "Backups"),
    el("p", { class: "muted" }, "A backup holds everything, also password hashes and the keys of logins. Whoever has the file can log in as anyone, so store it safely, and keep a copy on another machine."),
    ...(backups.length
      ? [el("div", { class: "table", tabindex: "0", role: "region", "aria-label": "Backup files" }, el("table", {},
          el("thead", {}, el("tr", {}, ...["File", "Size", "Made, UTC", ""].map((title) => el("th", { scope: "col" }, title)))),
          el("tbody", {}, ...[...backups].sort((a, b) => b.modified.localeCompare(a.modified)).map((backup) => el("tr", {},
            el("td", {}, backup.key, backup.key.startsWith(AUTO) ? el("span", { class: "muted" }, " scheduled") : ""),
            el("td", {}, size(backup.size)),
            el("td", {}, backup.modified.slice(0, 19)),
            el("td", {}, actions(backup.key)))))))]
      : [el("p", {}, "No backups yet.")]),
    el("div", { class: "columns" },
      el("section", { "aria-label": "New backup" }, el("h2", {}, "New backup"), create),
      el("section", { "aria-label": "Upload" }, el("h2", {}, "Upload"), upload),
      el("section", { "aria-label": "Schedule" }, el("h2", {}, "Schedule"), schedule)));
}
