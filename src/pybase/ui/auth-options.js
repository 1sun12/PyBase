// The login options of an auth collection, as a part of the form in collection.js.
import { api, currentLogin } from "./api.js";
import { confirmDialog, el, field, message } from "./dom.js";
import { button, optionInput, select, textarea } from "./inputs.js";

const LABELS = {
  authRule: "Who can log in", manageRule: "Who can manage the accounts", passwordAuth: "Password login", otp: "One-time codes",
  mfa: "Two-step login", oauth2: "OAuth2 login", authAlert: "Login alerts",
  verificationTemplate: "Email to verify an address", resetPasswordTemplate: "Email to reset a password",
  confirmEmailChangeTemplate: "Email to change an address",
};
const TOKENS = {
  authToken: ["Logins", "Everyone in the collection will be logged out"],
  passwordResetToken: ["Links to reset a password", "Links that were already sent will stop working"],
  verificationToken: ["Links to verify an address", "Links that were already sent will stop working"],
  emailChangeToken: ["Links to change an address", "Links that were already sent will stop working"],
  fileToken: ["Links to protected files", "Links that are in use will stop working"],
};
const PROFILE = { id: "Account id", name: "Name", username: "Username", avatarURL: "Picture" };
const ONLY_USERS = ["verificationTemplate", "confirmEmailChangeTemplate", "verificationToken", "emailChangeToken"]; // superusers don't have these

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const newSecret = () => [...crypto.getRandomValues(new Uint8Array(25))].map((byte) => byte.toString(16).padStart(2, "0")).join("");

function inWords(seconds) {
  const [size, unit] = [[86400, "day"], [3600, "hour"], [60, "minute"], [1, "second"]].find(([s]) => seconds >= s && seconds % s === 0) ?? [1, "second"];
  const count = seconds / size;
  return `${count.toLocaleString("en")} ${unit}${count === 1 ? "" : "s"}`;
}

/** What changes for logins, in words: [{title, text}]. */
export function authChanges(draft, stored) {
  const changes = [];
  const everyone = `Everyone in ${stored.name} will be logged out.`;
  for (const [key, label] of Object.entries(LABELS)) {
    if (same(draft[key], stored[key])) continue;
    const was = stored[key]?.enabled, is = draft[key]?.enabled;
    changes.push({ title: `${label}: ${was === is ? "changed" : is ? "turned on" : "turned off"}`, text: key === "authRule" ? everyone : "" });
  }
  for (const old of stored.oauth2.providers) {
    if (!draft.oauth2.providers.some((p) => p.name === old.name)) {
      changes.push({ title: `${old.displayName || old.name} is removed`, text: "Its client secret is deleted. Accounts that only use it can't log in any more." });
    }
  }
  for (const [key, [label, effect]] of Object.entries(TOKENS)) {
    if (draft[key].duration !== stored[key].duration) changes.push({ title: `${label} last ${inWords(draft[key].duration)}`, text: "" });
    if (draft[key].secret) changes.push({ title: `${label} get a new secret`, text: `${effect}.` });
  }
  if (!["passwordAuth", "otp", "oauth2"].some((key) => draft[key].enabled)) changes.push({ title: "Nobody can log in", text: "All ways to log in are turned off." });
  return changes;
}

/**
 * The parts of the form. `state` is the one of collection.js, `providers` the list of the API, `unique` the names of the
 * fields with a unique index, `names` those of all fields. Call `changed()` after a change of the draft, and
 * `redraw(name)` to draw the parts again, with the focus on the input with that name.
 */
export function authOptions({ state, providers, unique, names, changed, redraw }) {
  const { draft, stored, isNew } = state;
  const superusers = draft.name === "_superusers" && draft.system;
  const opened = (state.opened ??= new Set()); // the details that are open, and the rules that are being written

  const tests = (state.tests ??= {}); // the email tests on the page
  function part(title, key, note, content, locked = false) {
    const head = el("div", { class: "title" }, el("h2", {}, title));
    if (key) {
      head.append(optionInput(["check", "On"], `${key}.enabled`, draft[key].enabled, (enabled) => {
        draft[key].enabled = enabled;
        if (superusers && key === "otp") draft.mfa.enabled = enabled; // the API turns it on, too
        redraw(`${key}.enabled`);
      }, { locked }));
      head.querySelector("input").setAttribute("aria-label", `${title}: On`);
    }
    return el("section", { "aria-label": title }, head,
      ...(note ? [el("p", { class: "muted" }, note)] : []), ...(key && !draft[key].enabled ? [] : content()));
  }

  const grid = (...nodes) => el("div", { class: "grid" }, ...nodes);

  function details(key, title, ...content) {
    return el("details", { open: opened.has(key), toggle: (event) => (event.target.open ? opened.add(key) : opened.delete(key)) },
      el("summary", {}, title), ...content);
  }

  function seconds(label, name, target) {
    const node = optionInput(["int", `${label}, in seconds`, inWords(target.duration)], name, target.duration, (value) => {
      target.duration = value;
      node.querySelector("small").textContent = inWords(value);
      changed();
    });
    return node;
  }

  /** A rule: nobody but superusers (null), everyone (""), or a filter. */
  function rule(key, note, choices) {
    const writing = draft[key] || opened.has(key);
    const node = el("div", { class: "rule" },
      select(LABELS[key], [...choices, ["filter", "Whoever matches a filter"]], writing ? "filter" : String(draft[key]), (choice) => {
        if (choice === "filter") opened.add(key); // the draft stays as it is until a filter is written
        else {
          opened.delete(key);
          draft[key] = choice === "null" ? null : "";
        }
        redraw(choice === "filter" ? key : `${key}-choice`);
      }, { name: `${key}-choice`, disabled: superusers }));
    if (writing) {
      node.append(field("Filter", {
        name: key, value: draft[key] ?? "", required: true, disabled: superusers, class: "code", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
        input: (event) => { opened.add(key); draft[key] = event.target.value; changed(); },
      }));
    }
    node.append(el("small", { class: "muted" }, note));
    return node;
  }

  /** The test of a saved email text. It's made once, so that the address and the result stay when the form is drawn again. */
  function emailTest(test) {
    const to = field("Send a test to", {
      type: "email", value: currentLogin()?.email, keydown: (event) => { if (event.key === "Enter") { event.preventDefault(); send.click(); } },
    });
    const result = el("p", { role: "status" });
    const send = button("Send test", async () => {
      const input = to.querySelector("input");
      if (!input.value) input.focus();
      if (!input.value || !input.reportValidity()) return;
      send.disabled = true;
      result.className = "";
      result.textContent = "Sending...";
      try {
        await api("POST", "settings/test/email", { email: input.value, template: test, collection: stored.name });
        result.textContent = `Sent to ${input.value}.`;
      } catch (error) {
        result.className = "problem-text";
        result.textContent = [error.message, ...Object.values(error.data ?? {}).map((problem) => problem.message)].join(" ");
      }
      send.disabled = false;
      send.focus();
    });
    return el("div", { class: "email-test" }, el("div", { class: "test" }, to, send),
      el("p", { class: "muted" }, "The test uses the text that is saved, not your changes."), result);
  }

  /** An email text, with a test of the one that is saved. */
  function email(title, path, template, test, placeholders) {
    return details(path, title,
      field("Subject", { name: `${path}.subject`, value: template.subject, required: true, input: (event) => { template.subject = event.target.value; changed(); } }),
      textarea("Text, as HTML", template.body, (value) => { template.body = value; changed(); }, { name: `${path}.body`, required: true, rows: 10, class: "code" }),
      el("p", { class: "muted" }, `You can use {APP_NAME}, {APP_URL}, ${placeholders} and {RECORD:field}, such as {RECORD:email}.`),
      ...(isNew ? [] : [tests[test] ??= emailTest(test)]));
  }

  function passwordLogin() {
    const { passwordAuth } = draft;
    const choices = [...new Set([...unique, ...passwordAuth.identityFields])].filter((name) => name !== "tokenKey");
    return [
      el("fieldset", { name: "passwordAuth.identityFields", tabindex: "-1" }, el("legend", {}, "Log in with"),
        ...choices.map((name) => optionInput(["check", name], null, passwordAuth.identityFields.includes(name), (checked) => {
          passwordAuth.identityFields = choices.filter((n) => (n === name ? checked : passwordAuth.identityFields.includes(n)));
          changed();
        }))),
      el("p", { class: "muted" }, "A field with a unique index can be used."),
    ];
  }

  function oauth2Login() {
    const { oauth2 } = draft;
    const left = providers.filter((p) => !oauth2.providers.some((used) => used.name === p.name));
    // several providers have the same display name
    const title = (p) => `${providers.find((known) => known.name === p.name)?.displayName ?? p.name} (${p.name})`;
    return [
      el("p", {}, "Enter this redirect address at each provider: ", el("code", {}, new URL("../api/oauth2-redirect", location.href).href)),
      el("p", { class: "muted" }, "If your app has another public address, use that one in front of /api."),
      ...oauth2.providers.map((provider, i) => {
        const old = stored.oauth2.providers.find((p) => p.name === provider.name);
        const path = `oauth2.providers.${i}`;
        const text = (key, label, hint, more = {}) => {
          const node = field(label, {
            name: `${path}.${key}`, value: provider[key], autocomplete: "off", spellcheck: "false",
            input: (event) => { provider[key] = event.target.value.trim(); changed(); }, ...more,
          });
          if (hint) node.append(el("small", { class: "muted" }, hint));
          return node;
        };
        const custom = provider.name.startsWith("oidc");
        const known = custom ? "" : "Empty: the usual address";
        return el("fieldset", { class: "provider" }, el("legend", {}, title(provider)),
          grid(
            text("clientId", "Client ID", "", { required: true }),
            text("clientSecret", "Client secret", "", {
              type: "password", autocomplete: "new-password", value: provider.clientSecret, required: !old, placeholder: old ? "Set. Type to replace it" : "",
              input: (event) => {
                provider.clientSecret = event.target.value.trim();
                if (!provider.clientSecret) delete provider.clientSecret; // so the API keeps the one it has
                changed();
              },
            }),
            text("displayName", "Name on your login button", "Empty: the usual name")),
          details(`${provider.name}-more`, "Addresses and more", grid(
            text("authURL", "Login address", known, { type: "url", required: custom }),
            text("tokenURL", "Token address", known, { type: "url", required: custom }),
            text("userInfoURL", "Profile address", custom ? "Empty: the ID token is used" : known, { type: "url" }),
            optionInput(["lines", "Accepted issuers of ID tokens", "One per line"], `${path}.extra`, provider.extra?.issuers ?? [], (issuers) => {
              provider.extra = { ...provider.extra, issuers };
              changed();
            }),
            optionInput(["check", "Use PKCE. Turn it off only if the provider refuses it"], `${path}.pkce`, provider.pkce !== false, (on) => { provider.pkce = on; changed(); }))),
          button("Remove", () => {
            oauth2.providers.splice(i, 1);
            redraw("add-provider");
          }, { class: "risky", "aria-label": `Remove ${title(provider)}` }));
      }),
      ...(left.length ? [select("Add a provider", left.map((p) => [p.name, title(p)]), null, (name) => {
        const old = stored.oauth2.providers.find((p) => p.name === name);
        oauth2.providers.push(old ? structuredClone(old) : { name, clientId: "", authURL: "", tokenURL: "", userInfoURL: "", displayName: "", pkce: null, extra: {} });
        if (name.startsWith("oidc")) opened.add(`${name}-more`); // it has fields that are required
        redraw(`oauth2.providers.${oauth2.providers.length - 1}.clientId`);
      }, { name: "add-provider" })] : []),
      details("mappedFields", "What a new account gets from the provider", grid(...Object.entries(PROFILE).map(([key, label]) => select(label,
        [["", "Not copied"], ...names.map((name) => [name, name])], oauth2.mappedFields[key] ?? "",
        (name) => { oauth2.mappedFields[key] = name; changed(); }, { name: `oauth2.mappedFields.${key}` })))),
    ];
  }

  function token([key, [label, effect]]) {
    const renew = button(draft[key].secret ? "Keep the old secret" : "New secret", async () => {
      if (draft[key].secret) delete draft[key].secret;
      else if (await confirmDialog("Make a new secret?", "New secret", "Cancel", el("p", {}, `${effect} when you save.${superusers && key === "authToken" ? " That includes you." : ""}`))) {
        draft[key].secret = newSecret();
      } else return renew.focus();
      message(draft[key].secret ? "The new secret is used once you save." : "The secret stays.");
      redraw(`${key}.secret`);
    }, { name: `${key}.secret`, "aria-label": `${draft[key].secret ? "Keep the old secret" : "New secret"}: ${label}` });
    return el("div", { class: "token" }, seconds(label, `${key}.duration`, draft[key]), renew);
  }

  const forThis = ([key]) => !superusers || !ONLY_USERS.includes(key);
  return [
    part("Who can log in", null, superusers ? "These rules can't be changed for superusers." : "", () => [
      rule("authRule", "A change logs everyone out.", [["", "Everyone with an account"], ["null", "Nobody"]]),
      rule("manageRule", "They can change the email, password and verified state of an account without its password.", [["null", "Superusers only"]]),
    ]),
    part("Password login", "passwordAuth", superusers ? "It can't be turned off for superusers, because it's their only way in." : "", passwordLogin, superusers),
    part("One-time codes", "otp", superusers
      ? "This also turns on two-step login: every superuser then needs the password and a code. If emails don't arrive, run `pybase superuser otp EMAIL` on the server."
      : "People log in with a code from an email. It needs a mail server in the settings.", () => [
      grid(seconds("Valid for", "otp.duration", draft.otp),
        optionInput(["int", "Digits", "4 to 71"], "otp.length", draft.otp.length, (value) => { draft.otp.length = value; changed(); })),
      email("Email with the code", "otp.emailTemplate", draft.otp.emailTemplate, "otp", "{OTP}, {OTP_ID}"),
    ]),
    part("Two-step login", "mfa", superusers ? "It follows the one-time codes." : "A login needs two of the ways that are turned on here: password, one-time code and OAuth2.", () => [
      grid(seconds("Time for the second step", "mfa.duration", draft.mfa),
        optionInput(["text", "Only for accounts that match", "A filter, such as role = \"admin\". Empty: for everyone"], "mfa.rule", draft.mfa.rule,
          (value) => { draft.mfa.rule = value.trim(); changed(); }, { locked: superusers })),
    ], superusers),
    ...(superusers ? [] : [part("OAuth2 login", "oauth2", "People log in with their account at another service.", oauth2Login)]),
    part("Login alerts", "authAlert", "The owner of an account gets an email about a login from a new device.", () => [
      email("Email about the login", "authAlert.emailTemplate", draft.authAlert.emailTemplate, "login-alert", "{ALERT_INFO}"),
    ]),
    part("Emails", null, "", () => [["verificationTemplate", "verification"], ["resetPasswordTemplate", "password-reset"], ["confirmEmailChangeTemplate", "email-change"]]
      .filter(forThis).map(([key, test]) => email(LABELS[key], key, draft[key], test, "{TOKEN}"))),
    part("How long logins and links last", null, "", () => [grid(...Object.entries(TOKENS).filter(forThis).map(token))]),
  ];
}
