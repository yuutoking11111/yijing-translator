import {icon} from "../icons.js";

export function createDrawer() {
  const dialog = document.createElement("dialog");
  dialog.className = "drawer";
  dialog.setAttribute("aria-labelledby", "drawer-title");
  dialog.innerHTML = '<header class="drawer-header"><h2 id="drawer-title"></h2>' +
    '<button type="button" class="icon-button quiet" aria-label="关闭面板">' + icon("close") +
    '</button></header><div class="drawer-body"></div>';
  document.body.append(dialog);

  const title = dialog.querySelector("h2");
  const closeButton = dialog.querySelector("button");
  const body = dialog.querySelector(".drawer-body");
  let session;
  let closeTimer;
  let pressedBackdrop = false;

  function finish(restore = true) {
    clearTimeout(closeTimer);
    if (!session) return;
    const {trigger, onClose} = session;
    session = null;
    dialog.classList.remove("is-open");
    dialog.close();
    body.replaceChildren();
    onClose?.();
    if (restore) {
      const target = typeof trigger === "function" ? trigger() : trigger;
      if (target?.isConnected) target.focus({preventScroll: true});
    }
  }

  function close({immediate = false, restore = true} = {}) {
    if (!session) return;
    if (immediate || matchMedia("(prefers-reduced-motion: reduce)").matches) return finish(restore);
    if (!dialog.classList.contains("is-open")) return;
    dialog.classList.remove("is-open");
    closeTimer = setTimeout(() => finish(restore), 270);
  }

  closeButton.addEventListener("click", close);
  dialog.addEventListener("cancel", event => {
    event.preventDefault();
    close();
  });
  dialog.addEventListener("pointerdown", event => { pressedBackdrop = event.target === dialog; });
  dialog.addEventListener("click", event => {
    if (pressedBackdrop && event.target === dialog) close();
    pressedBackdrop = false;
  });

  return {
    open({label, content, trigger, onClose}) {
      finish(false);
      session = {trigger, onClose};
      title.textContent = label;
      body.replaceChildren(content);
      dialog.showModal();
      body.scrollTop = 0;
      dialog.getBoundingClientRect();
      dialog.classList.add("is-open");
      closeButton.focus({preventScroll: true});
    },
    setTitle(label) { title.textContent = label; },
    close,
  };
}
