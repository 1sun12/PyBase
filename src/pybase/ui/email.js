// The pages that need no login: the links in the default emails (#/auth/{action}/{token}), and the end of an OAuth2 login.
import { api } from "./api.js";
import { el, field, form } from "./dom.js";

const newPassword = () => [
  field("Password", { name: "password", type: "password", autocomplete: "new-password", required: true }),
  field("Repeat the password", { name: "passwordConfirm", type: "password", autocomplete: "new-password", required: true }),
];
const ACTIONS = {
  "confirm-verification": { title: "Verify your email", button: "Verify", done: "Your email is verified. You can close this page." },
  "confirm-password-reset": {
    title: "Choose a new password", button: "Save the password", fields: newPassword,
    done: "Your password is changed. You can log in with it now.",
  },
  "confirm-email-change": {
    title: "Confirm your new email", text: "Enter your current password to confirm the change.", button: "Confirm",
    fields: () => [field("Password", { name: "password", type: "password", autocomplete: "current-password", required: true })],
    done: "Your email is changed. Log in with the new address.",
  },
};
const RESULTS = {
  "oauth2-redirect-success": ["You are logged in", "You can close this window and go back to the app."],
  "oauth2-redirect-failure": ["The login failed", "Close this window, go back to the app and try again."],
};

function collectionOf(token) {
  try {
    return JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).collectionId;
  } catch {
    return null;
  }
}

const page = (title, ...content) => el("main", { class: "panel narrow" }, el("h1", {}, title), ...content);

/** The page for `#/auth/{path}`, or null if there is none. */
export function emailPage(path) {
  if (Object.hasOwn(RESULTS, path)) {
    window.close(); // only works in a popup, and leaves the text otherwise
    return page(...RESULTS[path]);
  }
  const [, name, token] = path.match(/^([a-z-]+)\/([\w.-]+)$/) ?? [];
  if (!Object.hasOwn(ACTIONS, name)) return null;
  const action = ACTIONS[name];
  const collection = collectionOf(token);
  if (typeof collection !== "string") return page(action.title, el("p", { class: "error", role: "alert" }, "This link is not valid."));

  const content = el("div", { class: "step" }, action.text ?? "", form(async (values) => {
    try {
      await api("POST", `collections/${encodeURIComponent(collection)}/${name}`, { token, ...values }, { anonymous: true });
    } catch (error) {
      if (error.data?.token) throw new Error("This link is not valid, or it has expired.");
      throw error;
    }
    content.replaceChildren(el("p", { role: "status" }, action.done));
    history.replaceState(null, "", location.pathname); // the token is used up
  }, ...(action.fields?.() ?? []), el("button", { class: "primary" }, action.button)));
  return page(action.title, content);
}
