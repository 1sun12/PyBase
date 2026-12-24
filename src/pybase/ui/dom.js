// Building blocks for the pages.

/** An element. Functions become event listeners. Children are nodes or text, and text is never read as HTML. */
export function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (typeof value === "function") node.addEventListener(name, value);
    else if (value === true) node.setAttribute(name, "");
    else if (value !== false && value != null) node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

let timer;

/** A short message at the bottom, such as "Saved". Errors belong next to their field or on the page instead. */
export function message(text) {
  const node = document.getElementById("message");
  node.textContent = text;
  clearTimeout(timer);
  timer = setTimeout(() => { node.textContent = ""; }, 8000);
}

/** Ask before something loses or exposes data. `action` and `cancel` are the buttons, `content` says what will happen, and its inputs must be valid. */
export function confirmDialog(title, action, cancel, ...content) {
  return new Promise((resolve) => {
    const valid = () => [...dialog.querySelectorAll("input")].every((input) => input.reportValidity());
    const dialog = el("dialog", {
      role: "alertdialog", "aria-labelledby": "dialog-title", "aria-describedby": "dialog-content",
      close: () => { dialog.remove(); resolve(dialog.returnValue === "yes"); },
    },
    el("h2", { id: "dialog-title" }, title),
    el("div", { id: "dialog-content" }, ...content),
    el("div", { class: "buttons" },
      el("button", { type: "button", click: () => dialog.close() }, cancel), // first, so it has the focus
      el("button", { type: "button", class: "danger", click: () => valid() && dialog.close("yes") }, action)));
    document.body.append(dialog);
    dialog.showModal();
  });
}

let ids = 0;

/** An input with its label. `attributes.name` is the name of the field in the API, so that its errors find it. */
export function field(label, attributes) {
  const id = `field-${++ids}`;
  return el("div", { class: "field" }, el("label", { for: id }, label), el("input", { id, ...attributes }));
}

/** Add a hint below the input of a `field()`, and read it out with the input. */
export function addHint(node, text) {
  const input = node.querySelector("input, select, textarea");
  const id = `hint-${input.id}`;
  input.setAttribute("aria-describedby", id);
  node.append(el("small", { id, class: "muted" }, text));
}

/** Ask for the name of something before it, or what is in it, is gone for good. */
export const confirmName = (title, action, name, text) => confirmDialog(title, action, "Cancel", el("p", {}, text),
  field(`Type ${name} to confirm`, { required: true, pattern: name.replaceAll(".", "\\."), title: `Type ${name}`, autocomplete: "off", autocapitalize: "off", spellcheck: "false" }));

/** Show an error of the API: next to the fields it names, and the rest above the buttons, which come last. */
export function showErrors(form, error) {
  const rest = [];
  for (const [name, problem] of Object.entries(error.data ?? {})) {
    const input = [...form.elements].find((i) => i.name === name);
    if (input && problem?.message) {
      const id = `error-${++ids}`;
      input.after(el("span", { id, class: "error" }, problem.message));
      input.setAttribute("aria-invalid", "true");
      input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), id].filter(Boolean).join(" ")); // after its hint
    } else {
      rest.push(problem?.message ? `${name}: ${problem.message}` : name);
    }
  }
  const first = form.querySelector("[aria-invalid]");
  if (!first || rest.length) (form.querySelector(".save") ?? form.lastElementChild).before(el("p", { class: "error", role: "alert" }, [error.message, ...rest].join(" ")));
  first?.focus();
}

/** Remove what showErrors added. */
export function clearErrors(form) {
  for (const node of form.querySelectorAll(".error")) node.remove();
  for (const input of form.querySelectorAll("[aria-invalid]")) {
    input.removeAttribute("aria-invalid");
    const hints = input.getAttribute("aria-describedby")?.split(" ").filter((id) => !id.startsWith("error-")).join(" ");
    if (hints) input.setAttribute("aria-describedby", hints);
    else input.removeAttribute("aria-describedby");
  }
}

/** A form that runs `send(values)` once per submit and shows the errors it throws. */
export function form(send, ...children) {
  const node = el("form", {
    submit: async (event) => {
      event.preventDefault();
      if (node.ariaBusy === "true") return;
      clearErrors(node);
      node.ariaBusy = "true";
      try {
        await send(Object.fromEntries(new FormData(node)));
      } catch (error) {
        showErrors(node, error);
      } finally {
        node.ariaBusy = "false";
      }
    },
  }, ...children);
  return node;
}
