// The login of superusers: a password, and a one-time code if two-step login is on.
import { api, startLogin } from "./api.js";
import { el, field, form } from "./dom.js";

const post = (action, body) => api("POST", `collections/_superusers/${action}`, body, { anonymous: true });

export function loginPage(note) {
  const step = el("div", { class: "step" });

  function show(...content) {
    step.replaceChildren(...content);
    step.querySelector("input").focus();
  }

  function askPassword(email = "") {
    show(
      el("h1", {}, "Log in to PyBase"),
      el("p", { class: "muted" }, "For superusers of this server."),
      ...(note ? [el("p", { role: "alert" }, note)] : []),
      form(async (values) => {
        let answer;
        try {
          answer = await post("auth-with-password", values);
        } catch (error) {
          if (error.body?.mfaId) return askCode(values.identity, error.body.mfaId);
          if (error.status === 400 && !Object.keys(error.data).length) error.message += " Check the email and the password.";
          throw error;
        }
        startLogin(answer);
      },
      field("Email", { name: "identity", type: "email", autocomplete: "username", required: true, value: email }),
      field("Password", { name: "password", type: "password", autocomplete: "current-password", required: true }),
      el("button", { class: "primary" }, "Log in")),
    );
  }

  async function askCode(email, mfaId) {
    let otpId = "", problem = "";
    try {
      ({ otpId } = await post("request-otp", { email }));
    } catch (error) {
      problem = error.message; // a code made on the server still works
    }
    show(
      el("h1", {}, "Enter your code"),
      problem ? el("p", { class: "error", role: "alert" }, `No code was sent. ${problem}`) : el("p", {}, `If this server can send emails, it was sent to ${email}.`),
      form(async (values) => startLogin(await post("auth-with-otp", { ...values, mfaId })),
        field("Code", { name: "password", autocomplete: "one-time-code", inputmode: "numeric", required: true }),
        el("details", { open: Boolean(problem) },
          el("summary", {}, "No email?"),
          el("p", {}, "Run this on the server, in the folder of your app. Then enter the code and its ID:"),
          el("pre", {}, `pybase superuser otp ${email}`),
          field("ID of the code", { name: "otpId", value: otpId, autocomplete: "off" })),
        el("div", { class: "buttons" },
          el("button", { class: "primary" }, "Log in"),
          el("button", { type: "button", click: () => askPassword(email) }, "Back"))),
    );
  }

  askPassword();
  return el("main", { class: "login" },
    el("div", { class: "panel" }, el("strong", { class: "app-name" }, "PyBase"), step),
    el("div", { class: "help" },
      el("strong", {}, "No account, or password forgotten?"),
      el("p", {}, "Run this on the server, in the folder of your app:"),
      el("pre", {}, "pybase superuser upsert EMAIL PASSWORD")));
}
