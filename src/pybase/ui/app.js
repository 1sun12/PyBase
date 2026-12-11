// Handles the links in the default emails: /_/#/auth/{action}/{token}
"use strict";

const ACTIONS = {
  "confirm-verification": { title: "Verify your email", button: "Verify", done: "Your email is verified. You can close this page." },
  "confirm-password-reset": {
    title: "Choose a new password", button: "Save the password", password: true, confirm: true,
    done: "Your password is changed. You can log in with it now.",
  },
  "confirm-email-change": {
    title: "Confirm your new email", text: "Enter your current password to confirm the change.", button: "Confirm", password: true,
    done: "Your email is changed. Log in with the new address.",
  },
};
const $ = (id) => document.getElementById(id);

function collectionOf(token) {
  try {
    return JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).collectionId;
  } catch {
    return null;
  }
}

const RESULTS = {
  "#/auth/oauth2-redirect-success": ["You are logged in", "You can close this window and go back to the app."],
  "#/auth/oauth2-redirect-failure": ["The login failed", "Close this window, go back to the app and try again."],
};

function show() {
  if (Object.hasOwn(RESULTS, location.hash)) {
    [$("title").textContent, $("text").textContent] = RESULTS[location.hash];
    window.close(); // only works in a popup, and leaves the text otherwise
    return;
  }
  const [, action, token] = location.hash.match(/^#\/auth\/([a-z-]+)\/([\w.-]+)$/) || [];
  const page = Object.hasOwn(ACTIONS, action) ? ACTIONS[action] : null;
  if (!page) return;
  const collection = collectionOf(token);
  $("title").textContent = page.title;
  $("text").textContent = page.text || "";
  if (typeof collection !== "string") {
    $("message").textContent = "This link is not valid.";
    return;
  }
  $("password-row").hidden = !page.password;
  $("confirm-row").hidden = !page.confirm;
  $("password").required = Boolean(page.password);
  $("confirm").required = Boolean(page.confirm);
  if (!page.confirm) $("password").autocomplete = "current-password";
  $("submit").textContent = page.button;
  $("form").hidden = false;

  $("form").onsubmit = async (event) => {
    event.preventDefault();
    $("message").textContent = "";
    $("submit").disabled = true;
    const body = { token };
    if (page.password) body.password = $("password").value;
    if (page.confirm) body.passwordConfirm = $("confirm").value;
    try {
      const response = await fetch(`../api/collections/${encodeURIComponent(collection)}/${action}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (response.ok) {
        $("form").hidden = true;
        $("text").textContent = page.done;
        history.replaceState(null, "", location.pathname); // the token is used up
        return;
      }
      const error = await response.json();
      const first = Object.values(error.data || {})[0];
      $("message").textContent = error.data?.token ? "This link is not valid, or it has expired." : first?.message || error.message;
    } catch {
      $("message").textContent = "The server could not be reached. Try again.";
    } finally {
      $("submit").disabled = false;
    }
  };
}

window.addEventListener("hashchange", () => location.reload());
show();
