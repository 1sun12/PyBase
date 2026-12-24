// The comments of a post, straight from PyBase's API. New ones appear while you read.
const section = document.getElementById("comments"), list = section.querySelector("ol"), form = section.querySelector("form");
const post = section.dataset.post, URL = "/api/collections/comments/records";
const filter = `post = "${post}"`;

const send = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function show(comment, isNew) {
  if (document.getElementById(comment.id)) return;
  const row = document.createElement("li"), name = document.createElement("b"), date = document.createElement("small"), text = document.createElement("p");
  row.id = comment.id;
  row.className = isNew ? "new" : "";
  name.textContent = comment.name;
  date.textContent = new Date(comment.created.replace(" ", "T")).toLocaleDateString("en-GB", { day: "numeric", month: "long" });
  text.textContent = comment.text;
  row.append(name, date, text);
  list.append(row);
}

async function load() {
  const answer = await fetch(`${URL}?perPage=200&sort=created&filter=${encodeURIComponent(filter)}`);
  (await answer.json()).items.forEach((comment) => show(comment));
}

const topic = `comments/*?options=${encodeURIComponent(JSON.stringify({ query: { filter } }))}`;
const events = new EventSource("/api/realtime");
events.addEventListener("PB_CONNECT", async (e) => {
  await send("/api/realtime", { clientId: e.lastEventId, subscriptions: [topic] });
  load();
});
events.addEventListener(topic, (e) => {
  const { action, record } = JSON.parse(e.data);
  if (action === "create") show(record, true);
  if (action === "delete") document.getElementById(record.id)?.remove();
});

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const alert = form.querySelector("[role=alert]"), values = Object.fromEntries(new FormData(form));
  try {
    const answer = await send(URL, { ...values, post }), body = await answer.json();
    alert.textContent = answer.ok ? "" : Object.values(body.data)[0]?.message ?? body.message;
    if (!answer.ok) return;
    show(body, true);
    form.elements.text.value = "";
  } catch {
    alert.textContent = "The server can't be reached. Your comment is still here, try again in a moment.";
  }
});
