// The app's settings.
import { api } from "./api.js";
import { confirmDialog, el, field, form, message } from "./dom.js";
import { button, difference, jsonView, optionInput, select } from "./inputs.js";

const isV4 = (ip) => /^\d+(\.\d+){3}$/.test(ip);
const toNumber = (ip) => ip.split(".").reduce((sum, part) => sum * 256 + Number(part), 0);

/** Whether an entry of the list surely leaves out the address. IPv6 has many spellings, so only the server compares those. */
function excludes(entry, ip) {
  const [network, bits = "32"] = entry.split("/");
  if (!isV4(network) || !isV4(ip)) return isV4(network) !== isV4(ip) || !entry.includes(":");
  const size = 2 ** (32 - Number(bits));
  return Math.floor(toNumber(network) / size) !== Math.floor(toNumber(ip) / size);
}

/** The API's nested errors as {"meta.appName": {message}}, which is how the inputs here are named. */
function flatErrors(data, path = []) {
  const out = {};
  for (const [key, value] of Object.entries(data ?? {})) {
    if (typeof value?.message === "string" && typeof value.code === "string") out[[...path, key].join(".")] = value;
    else Object.assign(out, flatErrors(value, [...path, key]));
  }
  return out;
}

const LEVELS = [["-4", "Debug and up"], ["0", "Info and up"], ["4", "Warnings and errors"], ["8", "Only errors"]];
const AUDIENCES = [["", "Everyone"], ["@guest", "Guests"], ["@auth", "Logged-in users"]];
const TEMPLATES = [["verification", "Verify an address"], ["password-reset", "Reset a password"], ["email-change", "Change an address"], ["otp", "One-time code"], ["login-alert", "Login alert"]];

// The changes that aren't saved: {stored, draft}, or null. They survive a look at another page or a login that has ended.
let kept = null;
window.addEventListener("login", (event) => { if (event.detail === "") kept = null; }); // logged out on purpose
window.addEventListener("beforeunload", (event) => { if (kept) event.preventDefault(); });

export async function settingsPage(view) {
  const [current, health] = await Promise.all([api("GET", "settings"), api("GET", "health")]);
  const { stored, draft } = kept ?? { stored: current, draft: structuredClone(current) };

  const part = (title, note, ...content) => el("section", { "aria-label": title }, el("h2", {}, title), ...(note ? [el("p", { class: "muted" }, note)] : []), ...content);
  const option = (kind, label, name, hint = "") => {
    const [group, key] = name.split(".");
    const node = optionInput([kind, label, hint], name, draft[group][key], (value) => { draft[group][key] = value; });
    if (kind === "int") node.querySelector("input").required = true; // an empty one would count as 0, which can delete the logs
    return node;
  };
  const text = (label, name, attributes = {}) => {
    const [group, key] = name.split(".");
    return field(label, { name, value: draft[group][key], autocomplete: "off", spellcheck: "false", input: (event) => { draft[group][key] = event.target.value; }, ...attributes });
  };
  const lines = (label, name, hint, [group, key] = name.split(".")) => optionInput(["lines", label, hint], name, draft[group][key], (value) => { draft[group][key] = value; });

  // --- rate limit rules, one line each ---
  const rulesNode = el("div", { class: "limit-rules" });
  function drawRules() {
    const { rules } = draft.rateLimits;
    rulesNode.replaceChildren(...rules.map((rule, i) => el("fieldset", {},
      el("legend", {}, `Rule ${i + 1}`),
      field("What it covers", { name: `rateLimits.rules.${i}.label`, value: rule.label, required: true, autocomplete: "off", spellcheck: "false", input: (e) => { rule.label = e.target.value.trim(); } }),
      select("For", AUDIENCES, rule.audience, (value) => { rule.audience = value; }, { name: `rateLimits.rules.${i}.audience` }),
      field("Requests", { name: `rateLimits.rules.${i}.maxRequests`, type: "number", min: 1, step: 1, required: true, value: rule.maxRequests, input: (e) => { rule.maxRequests = Math.trunc(e.target.valueAsNumber || 0); } }),
      field("In seconds", { name: `rateLimits.rules.${i}.duration`, type: "number", min: 1, step: 1, required: true, value: rule.duration, input: (e) => { rule.duration = Math.trunc(e.target.valueAsNumber || 0); } }),
      button(`Remove rule ${i + 1}`, () => { rules.splice(i, 1); drawRules(); drawChanges(); rulesNode.nextElementSibling?.focus(); }, { class: "link" }))));
  }
  drawRules();

  // --- a test email, with what is saved ---
  const testTo = field("Send to", {
    type: "email", autocomplete: "off",
    keydown: (event) => { // Enter here must not save the whole form
      if (event.key === "Enter") {
        event.preventDefault();
        sendTest.click();
      }
    },
  });
  const testResult = el("p", { role: "status" });
  let template = TEMPLATES[0][0];
  const sendTest = button("Send a test email", async () => {
    const email = testTo.querySelector("input").value.trim();
    if (!email) return testTo.querySelector("input").focus();
    sendTest.disabled = true;
    testResult.className = "muted";
    testResult.textContent = "Sending...";
    try {
      await api("POST", "settings/test/email", { email, template });
      testResult.className = "";
      testResult.textContent = `Sent to ${email}.`;
    } catch (error) {
      testResult.className = "error";
      testResult.textContent = [error.message, ...Object.values(error.data ?? {}).map((p) => p.message).filter(Boolean)].join(" ");
    }
    sendTest.disabled = false;
  });

  const proxy = health.data?.possibleProxyHeader;
  const proxyNote = proxy && !stored.trustedProxy.headers.includes(proxy)
    ? [el("p", { class: "problem-text", role: "status" }, `This request came with a ${proxy} header, so PyBase may run behind a proxy. It sees you as ${health.data.realIP}. If that's the proxy, name the header here.`)]
    : [];

  // --- what is sent, and what it would break ---
  const changesNode = el("aside", { "aria-label": "What will be sent" });
  function drawChanges() {
    const patch = difference(draft, stored);
    kept = Object.keys(patch).length ? { stored, draft } : null;
    const own = health.data?.realIP;
    const lockedOut = patch.superuserIPs?.length && own && patch.superuserIPs.every((entry) => excludes(entry, own));
    changesNode.replaceChildren(el("h2", {}, "What will be sent"),
      Object.keys(patch).length ? jsonView(patch) : el("p", { class: "muted" }, "Nothing yet."),
      ...(lockedOut ? [el("div", { class: "change lost", role: "alert" },
        el("strong", {}, "This would lock you out"),
        el("span", {}, `Your address, ${own}, isn't in the list. Locked out already? Run this on the server, and restart it:`),
        el("code", {}, "pybase superuser ips"),
        button(`Add ${own}`, () => {
          draft.superuserIPs.push(own);
          const list = node.elements.superuserIPs;
          list.value = draft.superuserIPs.join("\n");
          drawChanges();
          list.focus();
        }))] : []));
  }

  const node = form(async () => {
    const patch = difference(draft, stored);
    if (!Object.keys(patch).length) return message("There is nothing to save.");
    const losing = (patch.logs?.maxDays !== undefined && patch.logs.maxDays < stored.logs.maxDays) || patch.logs?.minLevel > stored.logs.minLevel;
    if (losing && !await confirmDialog("Delete log entries?", "Save and delete", "Cancel",
      el("p", {}, patch.logs.maxDays === 0 ? "With 0 days, all entries are deleted, and no new ones are stored." : "Entries that the new values wouldn't store are deleted now. Only a backup can bring them back."))) return;
    const focused = document.activeElement;
    const parts = node.querySelector(".parts");
    parts.inert = true; // the page is loaded again after saving, so what is typed until then would be lost
    try {
      await api("PATCH", "settings", patch);
    } catch (error) {
      parts.inert = false;
      focused.focus(); // form() moves it to the first error, if there is one
      const problems = {};
      for (const [name, problem] of Object.entries(flatErrors(error.data))) {
        const list = name.replace(/\.\d+$/, ""); // an entry of a list has no input of its own
        const item = !node.elements[name] && list !== name && draft[list.split(".")[0]];
        const entry = item && (Array.isArray(item) ? item : item[list.split(".")[1]])?.[name.split(".").pop()];
        problems[item ? list : name] = entry ? { ...problem, message: `${entry}: ${problem.message}` } : problem;
      }
      error.data = problems;
      throw error;
    }
    kept = null;
    window.dispatchEvent(new CustomEvent("collections")); // the frame shows the app's name
    message("Saved.");
  },
  el("div", { class: "parts" }, el("h1", {}, "Settings"),
  part("Application", "", text("Name", "meta.appName", { required: true }), text("Public address", "meta.appURL", { required: true, type: "url" }),
    text("Name of the sender", "meta.senderName", { required: true }), text("Address of the sender", "meta.senderAddress", { required: true, type: "email" })),
  part("Email", "Where the emails of PyBase are sent through.",
    option("check", "Send emails", "smtp.enabled"),
    text("Server", "smtp.host"), option("int", "Port", "smtp.port"),
    text("User name", "smtp.username"),
    // the API never returns it, so an empty input means that it stays
    field("Password", { name: "smtp.password", type: "password", autocomplete: "new-password", placeholder: "Not shown. Type to replace it", value: draft.smtp.password, input: (event) => {
      if (event.target.value) draft.smtp.password = event.target.value;
      else delete draft.smtp.password;
    } }),
    option("check", "Use TLS from the start", "smtp.tls", "Usually on port 465. Otherwise the connection is upgraded if the server can."),
    select("Login method", [["PLAIN", "PLAIN"], ["LOGIN", "LOGIN"]], draft.smtp.authMethod || "PLAIN", (value) => { draft.smtp.authMethod = value; }, { name: "smtp.authMethod" }),
    text("Name of this server", "smtp.localName"),
    el("div", { class: "test" }, el("p", { class: "muted" }, "The test uses what is saved, not your changes."), testTo,
      select("Kind of email", TEMPLATES, template, (value) => { template = value; }), sendTest, testResult)),
  part("Rate limits", "How many requests one address may send. Superusers aren't limited.",
    option("check", "Limit requests", "rateLimits.enabled"), rulesNode,
    button("Add rule", () => { draft.rateLimits.rules.push({ label: "", audience: "", duration: 10, maxRequests: 100 }); drawRules(); drawChanges(); rulesNode.querySelector("fieldset:last-child input")?.focus(); }),
    lines("Addresses that aren't limited", "rateLimits.excludedIPs", "One IP address or subnet per line.")),
  part("Superuser addresses", "Superusers can only log in and work from these addresses. Empty means from anywhere.",
    optionInput(["lines", "Allowed addresses", "One IP address or subnet per line."], "superuserIPs", draft.superuserIPs, (value) => { draft.superuserIPs = value; })),
  part("Behind a proxy", "Only set this if PyBase can't be reached except through the proxy, or visitors can fake their address.",
    ...proxyNote, lines("Headers with the visitor's address", "trustedProxy.headers", "One per line, such as X-Forwarded-For."),
    option("check", "Use the first address in the header, not the last", "trustedProxy.useLeftmostIP")),
  part("Logs", "",
    option("int", "Days to keep", "logs.maxDays", "0 stores nothing, and deletes the logs when you save."),
    select("What to store", LEVELS, String(draft.logs.minLevel), (value) => { draft.logs.minLevel = Number(value); }, { name: "logs.minLevel" }),
    option("check", "Store the visitor's IP address", "logs.logIP"), option("check", "Store the id of the logged-in account", "logs.logAuthId"),
    option("int", "Largest entry, in bytes", "logs.maxDataSize", "0 means 16 KiB.")),
  part("Batch requests", "Several record changes in one request.",
    option("check", "Allow batch requests", "batch.enabled"), option("int", "Requests in one batch", "batch.maxRequests"),
    option("int", "Seconds a batch may take", "batch.timeout"), option("int", "Largest batch, in bytes", "batch.maxBodySize", "0 means 128 MiB."))),
  el("div", { class: "side" }, changesNode, el("div", { class: "buttons save" }, el("button", { class: "primary" }, "Save settings"),
    button("Discard", () => { kept = null; window.dispatchEvent(new CustomEvent("collections")); }))));
  node.classList.add("collection", "settings"); // the same layout as the form of a collection
  for (const type of ["input", "change"]) node.addEventListener(type, drawChanges);
  drawChanges();

  view.append(el("header", { class: "request" }, el("strong", { class: "write" }, "PATCH"), " /api/settings"), node);
}
