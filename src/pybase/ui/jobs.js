// The scheduled jobs, each with a button that starts it.
import { api } from "./api.js";
import { el, message } from "./dom.js";
import { button } from "./inputs.js";

export async function jobsPage(view) {
  const jobs = await api("GET", "crons");
  view.append(
    el("header", { class: "request" }, el("strong", {}, "GET"), " /api/crons"),
    el("h1", {}, "Jobs"),
    el("p", { class: "muted" }, "They run while the server runs. You add your own in your app file. Those that start with __pb belong to PyBase."),
    el("div", { class: "table", tabindex: "0", role: "region", "aria-label": "Scheduled jobs" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["Job", "When, UTC", ""].map((title) => el("th", { scope: "col" }, title)))),
      el("tbody", {}, ...jobs.map(({ id, expression }) => el("tr", {},
        el("td", {}, id), el("td", {}, el("code", {}, expression)),
        el("td", {}, button("Start now", async () => {
          try {
            await api("POST", `crons/${encodeURIComponent(id)}`);
            message(`${id} was started. If it fails, that's in the logs.`);
          } catch (error) {
            message(error.message);
          }
        }, { class: "link", "aria-label": `Start ${id} now` }))))))));
}
