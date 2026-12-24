// The login, and the one function for all API requests.

const KEY = "pybase-login";
const REFRESH_AFTER = 60_000; // short, because a login may be set to last only a few minutes

// {token, email, time}, or null. sessionStorage ends with the tab. Where the browser blocks it, the login ends with the page.
let login = null;
try {
  login = JSON.parse(sessionStorage.getItem(KEY));
} catch { /* blocked */ }

export const currentLogin = () => login;

function save(value) {
  login = value;
  try {
    if (value) sessionStorage.setItem(KEY, JSON.stringify(value));
    else sessionStorage.removeItem(KEY);
  } catch { /* blocked */ }
}

const loginFrom = ({ token, record }) => ({ token, email: record.email, time: Date.now() });

/** Use the answer of a login request. */
export function startLogin(answer) {
  save(loginFrom(answer));
  window.dispatchEvent(new CustomEvent("login"));
}

/** Back to the login page, with an optional note that says why. */
export function endLogin(note = "") {
  save(null);
  window.dispatchEvent(new CustomEvent("login", { detail: note }));
}

export class ApiError extends Error {
  constructor(status, body) {
    super(body.message);
    this.status = status; // 0 if there was no answer
    this.body = body;
    this.data = body.data ?? {}; // {field: {code, message}}
  }
}

async function send(method, path, body, token, parse = JSON.parse) {
  const headers = token ? { Authorization: token } : {};
  if (body !== undefined && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  let response, text;
  try {
    response = await fetch(`../api/${path}`, { method, headers, body });
    text = await response.text();
  } catch {
    throw new ApiError(0, { message: "The server could not be reached. Try again." });
  }
  let result = null;
  try {
    result = text ? parse(text) : null;
  } catch { // not from PyBase, e.g. the error page of a proxy
    throw new ApiError(response.status, { message: `The server sent an unexpected answer (status ${response.status}).` });
  }
  if (!response.ok) throw new ApiError(response.status, { ...result, message: result?.message || `The request failed (status ${response.status}).` });
  return result;
}

/** Run a request with the login, and go back to the login page if the server no longer accepts it. */
async function sendAs(user, method, path, body, parse) {
  try {
    return await send(method, path, body, user.token, parse);
  } catch (error) {
    if (error.status === 401 && login?.token === user.token) endLogin("Your login has ended. Log in again.");
    throw error;
  }
}

let refreshing = null;

async function refresh(user) {
  const answer = await sendAs(user, "POST", "collections/_superusers/auth-refresh");
  if (login?.token === user.token) save(loginFrom(answer)); // not after a logout in the meantime
}

/**
 * Send a request to the API and return the parsed answer, or null if it's empty. Throws an ApiError.
 * `path` comes after /api/: use encodeURIComponent on every name and value in it. `body` is an object or FormData.
 * `anonymous` leaves out the login, and `parse` reads the answer instead of JSON.parse.
 */
export async function api(method, path, body, { anonymous = false, parse } = {}) {
  // the browser would shorten the address, and "records/.." would become the whole collection
  // an encoded slash counts too: the server redirects "..%2F" to ".."
  if (path.split("?")[0].split("/").some((part) => /^(\.|%2e){1,2}$|%2f|%5c/i.test(part))) throw new ApiError(404, { message: "The requested resource wasn't found." });
  if (anonymous || !login) return send(method, path, body, undefined, parse);
  if (Date.now() - login.time > REFRESH_AFTER) {
    await (refreshing ??= refresh(login).finally(() => { refreshing = null; }));
    if (!login) throw new ApiError(401, { message: "You are logged out." });
  }
  return sendAs(login, method, path, body, parse);
}
