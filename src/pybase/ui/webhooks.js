// Webhooks: where record changes are sent. They are part of the settings, and sending the list replaces it.
import { api } from "./api.js";
import { confirmDialog, el, field, form, message } from "./dom.js";
import { button, copyButton, same } from "./inputs.js";

const EVENTS = ["create", "update", "delete"];
const HISTORY = 20; // deliveries that are shown for a webhook

/**
 * Change the list. Sending it replaces it, and a webhook that is left out is deleted, so `change` gets the list as it is
 * right now, each webhook named by its id. This page may be older than another change, in this tab or another.
 */
async function changeList(change) {
  const { webhooks } = await api("GET", "settings?fields=webhooks");
  const list = change(webhooks.map(({ id }) => ({ id })));
  try {
    return await api("PATCH", "settings", { webhooks: list });
  } catch (error) {
    error.positions = list;
    throw error;
  }
}

/** Put `item` in the place of the webhook with its id. */
const changeOne = (item) => changeList((all) => {
  if (!all.some(({ id }) => id === item.id)) throw new Error("This webhook was deleted in the meantime. Nothing was saved.");
  return all.map((w) => (w.id === item.id ? item : w));
});

function checkboxes(legend, name, options, chosen) {
  return el("fieldset", { class: "choices", name, tabindex: "-1" }, el("legend", {}, legend),
    ...options.map(([value, label]) => el("label", {}, el("input", { type: "checkbox", name, value, checked: chosen.includes(value) }), ` ${label}`)));
}

const chosen = (node, name) => [...node.querySelectorAll(`input[name="${name}"]:checked`)].map((input) => input.value);

/** The API's errors for the item at `position`, as {name: {message}}. */
function errorsOf(error, position) {
  const item = error.data?.webhooks?.[position];
  const data = {};
  for (const [key, value] of Object.entries(item ?? {})) if (typeof value?.message === "string") data[key] = value;
  const whole = error.data?.webhooks;
  if (typeof whole?.message === "string") data.webhooks = whole;
  return data;
}

function editor({ webhook, collections, save }) {
  // a system collection is only there if someone chose it over the API, so that saving doesn't drop it
  const usable = collections.filter((c) => c.type !== "view" && (!c.system || webhook.collections.includes(c.id))).map((c) => [c.id, c.name]);
  const node = form(async ({ name, url }) => {
    const events = chosen(node, "events");
    const picked = chosen(node, "collections");
    try {
      await save({ name: name.trim(), url: url.trim(), events, collections: picked });
    } catch (error) {
      error.data = error.webhookData ?? error.data;
      throw error;
    }
  },
  field("Name", { name: "name", required: true, maxlength: 100, value: webhook.name, autocomplete: "off" }),
  field("Address", { name: "url", required: true, type: "url", value: webhook.url, autocomplete: "off", spellcheck: "false", placeholder: "https://example.com/hook" }),
  el("small", { class: "muted" }, "Only the public internet can be reached, unless your app file allows a server of your own network. Over http, others on the way can read the records."),
  checkboxes("Collections", "collections", usable, webhook.collections),
  checkboxes("Events", "events", EVENTS.map((e) => [e, e]), webhook.events),
  el("button", { class: "primary" }, webhook.id ? "Save the webhook" : "Add the webhook"));
  return node;
}

/** What was sent, and how it went. One that is still waiting can be sent again now: `again` gets its id as the button's value. */
function deliveries(items, again) {
  if (!items.length) return el("p", { class: "muted" }, "Nothing was sent in the last 7 days. New deliveries appear after their first try.");
  const results = {
    delivered: ({ status }) => `delivered, answered with ${status}`,
    waiting: ({ error, nextTry }) => `${error || "not tried yet"}, next try at ${nextTry.slice(0, 19)}`,
    failed: ({ error }) => `${error}, given up`,
    stopped: ({ error }) => `${error || "not sent"}, stopped with the webhook`,
  };
  return el("div", { class: "table", tabindex: "0", role: "region", "aria-label": "Deliveries" }, el("table", {},
    el("thead", {}, el("tr", {}, ...["Time, UTC", "Event", "Tries", "Result", ""].map((title) => el("th", { scope: "col" }, title)))),
    el("tbody", {}, ...items.map((item) => el("tr", {},
      el("td", {}, item.created.slice(0, 19)),
      el("td", {}, item.event),
      el("td", {}, String(item.tries)),
      el("td", { class: item.state === "delivered" ? null : "problem-text" }, results[item.state](item)),
      el("td", {}, ...(item.state === "waiting" ? [button("Send again", again, { class: "link", value: item.id })] : [])))))));
}

export async function webhooksPage(view) {
  const list = el("ul", { class: "webhooks" });
  const none = el("p", {}, "No webhooks yet.");
  let collections;
  let cards = []; // {webhook, node, showState}

  /** Show the webhooks as they are now. A card stays if only its switch changed, because someone may be typing in it. */
  async function load() {
    const [{ webhooks }, { items }] = await Promise.all([
      api("GET", "settings?fields=webhooks"),
      api("GET", "collections?perPage=1000&skipTotal=1&sort=name&fields=id,name,type,system"),
    ]);
    collections = items;
    cards = webhooks.map((webhook) => {
      const old = cards.find((c) => c.webhook.id === webhook.id);
      if (!old || !same({ ...old.webhook, enabled: webhook.enabled }, webhook)) return card(webhook);
      old.webhook.enabled = webhook.enabled;
      old.showState();
      return old;
    });
    list.replaceChildren(...cards.map(({ node }) => node));
    none.hidden = cards.length > 0;
  }

  const nameOf = (id) => collections.find((c) => c.id === id)?.name ?? "a deleted collection";

  const card = (webhook) => {
    const problem = el("p", { class: "error", hidden: true });
    const result = el("p", { role: "status" });
    const history = el("div", {});
    const act = (run) => async ({ currentTarget: pressed }) => {
      problem.hidden = true;
      result.textContent = "";
      try {
        await run(pressed.value);
      } catch (error) {
        problem.textContent = error.message;
        problem.hidden = false;
      }
      if (pressed.isConnected) pressed.focus();
    };
    async function showHistory() {
      const filter = encodeURIComponent(`webhook = "${webhook.id}"`);
      const { items } = await api("GET", `webhooks/deliveries?perPage=${HISTORY}&skipTotal=1&sort=-created&filter=${filter}`);
      history.replaceChildren(deliveries(items, act(async (id) => {
        const { state, error } = await api("POST", `webhooks/deliveries/${encodeURIComponent(id)}/retry`);
        await showHistory();
        result.textContent = state === "delivered" ? "It was delivered." : `It failed again: ${error}`;
      })));
    }
    const editing = el("details", {}, el("summary", {}, `Edit ${webhook.name}`), editor({
      webhook, collections,
      save: async (values) => {
        const item = { id: webhook.id, ...values };
        try {
          await changeOne(item);
        } catch (error) {
          error.webhookData = errorsOf(error, error.positions?.indexOf(item) ?? -1);
          throw error;
        }
        message("Saved.");
        await load();
        cards.find((c) => c.webhook.id === webhook.id)?.node.querySelector("summary").focus();
      },
    }));
    const state = el("span", {});
    const toggle = button("", act(async () => {
      await changeOne({ id: webhook.id, enabled: !webhook.enabled });
      await load();
    }));
    const showState = () => {
      state.textContent = webhook.enabled ? "On" : "Off";
      state.className = webhook.enabled ? "" : "muted";
      toggle.textContent = webhook.enabled ? "Switch off" : "Switch on";
      toggle.ariaLabel = `Switch ${webhook.name} ${webhook.enabled ? "off" : "on"}`;
    };
    showState();
    const node = el("li", { class: "webhook" },
      el("div", { class: "title" }, el("h2", {}, webhook.name), state),
      el("p", {}, el("code", {}, webhook.url)),
      el("p", { class: "muted" }, `${webhook.events.join(", ")} in ${webhook.collections.map(nameOf).join(", ")}. The secret is set.`),
      el("div", { class: "buttons" },
        toggle,
        button("Send a test", act(async () => {
          const { status } = await api("POST", "settings/test/webhook", { id: webhook.id });
          result.textContent = `The receiver answered with ${status}.`;
        }), { "aria-label": `Send a test to ${webhook.name}` }),
        button("History", act(showHistory), { "aria-label": `History of ${webhook.name}` }),
        button("Delete", act(async () => {
          const sure = await confirmDialog(`Delete ${webhook.name}?`, "Delete webhook", "Cancel",
            el("p", {}, "Its waiting requests aren't sent, and its secret is gone. To get it back, you have to add it again, and give the receiver the new secret."));
          if (!sure) return;
          await changeList((all) => all.filter(({ id }) => id !== webhook.id));
          message(`${webhook.name} is deleted.`);
          await load();
          view.parentElement?.focus();
        }), { class: "risky", "aria-label": `Delete ${webhook.name}` })),
      problem, result, history, editing);
    return { webhook, node, showState };
  };

  await load();
  // a new webhook shows its secret once, in the answer that adds it
  const secretNode = el("div", {});
  const adding = editor({
    webhook: { name: "", url: "", events: [...EVENTS], collections: [] },
    collections,
    save: async (values) => {
      let answer;
      try {
        answer = await changeList((all) => [...all, values]);
      } catch (error) {
        error.webhookData = errorsOf(error, error.positions?.indexOf(values) ?? -1);
        throw error;
      }
      const added = answer.webhooks.at(-1);
      secretNode.replaceChildren(el("div", { class: "secret", role: "status" },
        el("h2", {}, `${added.name} is added`),
        el("p", {}, "Save its secret now. The receiver needs it to check the requests, and it won't be shown again."),
        el("pre", {}, added.secret),
        el("div", { class: "buttons" }, copyButton("Copy", () => added.secret), button("I have saved it", () => {
          secretNode.replaceChildren();
          view.parentElement?.focus();
        }))));
      adding.reset();
      await load();
    },
  });

  view.append(
    el("header", { class: "request" }, el("strong", { class: "write" }, "PATCH"), " /api/settings"),
    el("h1", {}, "Webhooks"),
    el("p", { class: "muted" }, "PyBase sends every change that fits, with the whole record, to these addresses, whatever the API rules of the collection are. Hidden fields and passwords are never sent."),
    secretNode,
    list, none,
    el("section", { "aria-label": "Add a webhook" }, el("h2", {}, "Add a webhook"), adding));
}
