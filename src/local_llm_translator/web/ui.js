import {icon} from "./icons.js";
import {bindLeafTabs} from "./motion.js";

export function html(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

export function button(label, {action, type = "button", className = "", symbol, attrs = ""} = {}) {
  return `<button type="${type}" class="${className}" ${action ? `data-action="${action}"` : ""} ${attrs}>
    ${symbol ? icon(symbol) : ""}<span>${html(label)}</span></button>`;
}

export function options(values, current) {
  return Object.entries(values).map(([id, label]) =>
    `<option value="${html(id)}"${id === current ? " selected" : ""}>${html(label)}</option>`).join("");
}

export function tabs(items, selected, panel, label) {
  return `<div class="leaf-tabs" role="tablist" aria-label="${html(label)}">${items.map(([id, text]) => {
    const active = id === selected;
    return `<button type="button" role="tab" id="tab-${id}" data-tab="${id}" aria-controls="${typeof panel === "function" ? panel(id) : panel}"
      aria-selected="${active}" tabindex="${active ? 0 : -1}">${html(text)}</button>`;
  }).join("")}</div>`;
}

export function bindTabs(root, activate) {
  const list = root.querySelector('[role="tablist"]');
  const moveIndicator = bindLeafTabs(list);
  list.addEventListener("click", event => {
    const tab = event.target.closest("[data-tab]");
    if (tab) activate(tab.dataset.tab);
  });
  list.addEventListener("keydown", event => {
    const items = [...list.querySelectorAll("[data-tab]")];
    const index = items.indexOf(document.activeElement);
    const next = {
      ArrowRight: (index + 1) % items.length, ArrowLeft: (index + items.length - 1) % items.length,
      Home: 0, End: items.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const id = items[next].dataset.tab;
    activate(id);
    root.querySelector(`#tab-${id}`)?.focus();
  });
  return moveIndicator;
}

export function selectTab(root, selected, moveIndicator) {
  for (const tab of root.querySelectorAll('[role="tab"]')) {
    const active = tab.dataset.tab === selected;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
  }
  moveIndicator();
}

export function feedback(element, message = "", tone = "") {
  element.textContent = message;
  element.dataset.tone = tone;
}

export function bindActions(root, handlers) {
  root.addEventListener("click", event => {
    const target = event.target.closest("[data-action]");
    if (target && root.contains(target)) handlers[target.dataset.action]?.(target, event);
  });
}

export function confirmAction(title, message, label, {files = []} = {}) {
  const dialog = document.createElement("dialog");
  dialog.setAttribute("aria-labelledby", "confirm-title");
  dialog.innerHTML = `<form method="dialog"><h2 id="confirm-title">${html(title)}</h2>
    <p>${html(message)}</p>
    ${files.length ? `<ul class="conflict-files">${files.map(file => `<li>${html(file)}</li>`).join("")}</ul>` : ""}
    <div class="actions dialog-actions"><button value="cancel" autofocus>取消</button>
    <button class="primary" value="confirm">${html(label)}</button></div></form>`;
  document.body.append(dialog);
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      resolve(dialog.returnValue === "confirm");
      dialog.remove();
    }, {once: true});
    dialog.showModal();
  });
}

export function emptyRow(columns, message) {
  return `<tr><td class="empty-row" colspan="${columns}">${html(message)}</td></tr>`;
}
