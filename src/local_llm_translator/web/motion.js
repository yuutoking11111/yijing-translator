const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const svgNS = "http://www.w3.org/2000/svg";

export function bindLeafTabs(container) {
  const indicator = document.createElement("span");
  indicator.className = "leaf-indicator";
  indicator.setAttribute("aria-hidden", "true");
  container.prepend(indicator);
  function update() {
    const active = container.querySelector('[aria-selected="true"]');
    if (!active?.offsetWidth) return;
    indicator.style.width = active.offsetWidth + "px";
    indicator.style.transform = "translateX(" + active.offsetLeft + "px)";
    indicator.hidden = false;
  }
  indicator.hidden = true;
  const observer = new ResizeObserver(update);
  observer.observe(container);
  for (const tab of container.querySelectorAll("[data-tab]")) observer.observe(tab);
  update();
  return update;
}

export function bindSpotlight(card) {
  card.addEventListener("pointermove", event => {
    if (reducedMotion.matches || event.pointerType === "touch") return;
    const rect = card.getBoundingClientRect();
    card.style.setProperty("--mx", event.clientX - rect.left + "px");
    card.style.setProperty("--my", event.clientY - rect.top + "px");
  }, {passive: true});
}

export function bindMagnetGrid(svg) {
  const dots = Array.from({length: 28}, (_, index) => {
    const el = document.createElementNS(svgNS, "circle");
    const x = 18 + index % 7 * 21;
    const y = 18 + Math.floor(index / 7) * 19;
    el.setAttribute("cx", x);
    el.setAttribute("cy", y);
    el.setAttribute("r", "2.2");
    svg.append(el);
    return {el, x, y, dx: 0, dy: 0, vx: 0, vy: 0};
  });
  let point;
  let frame = 0;

  function animate() {
    frame = 0;
    if (!svg.isConnected) return;
    let moving = false;
    for (const dot of dots) {
      const dx = point ? point.x - dot.x : 0;
      const dy = point ? point.y - dot.y : 0;
      const weight = Math.max(0, 1 - Math.hypot(dx, dy) / 51);
      const tx = reducedMotion.matches ? 0 : dx * weight * 0.64;
      const ty = reducedMotion.matches ? 0 : dy * weight * 0.64;
      dot.vx = (dot.vx + (tx - dot.dx) * 0.19) * 0.68;
      dot.vy = (dot.vy + (ty - dot.dy) * 0.19) * 0.68;
      dot.dx += dot.vx;
      dot.dy += dot.vy;
      const unsettled = Math.hypot(dot.dx - tx, dot.dy - ty, dot.vx, dot.vy) > 0.08;
      if (reducedMotion.matches || !unsettled) {
        dot.dx = tx;
        dot.dy = ty;
        dot.vx = dot.vy = 0;
      } else moving = true;
      dot.el.setAttribute("transform", "translate(" + dot.dx + " " + dot.dy + ")");
      dot.el.setAttribute("r", 2.2 + Math.hypot(dot.dx, dot.dy) * 0.13);
      dot.el.style.opacity = String(Math.min(0.88, 0.33 + Math.hypot(dot.dx, dot.dy) * 0.07));
    }
    if (moving) schedule();
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(animate);
  }
  svg.addEventListener("pointermove", event => {
    if (reducedMotion.matches || event.pointerType === "touch") return;
    const matrix = svg.getScreenCTM();
    if (!matrix) return;
    point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    schedule();
  }, {passive: true});
  svg.addEventListener("pointerleave", () => { point = null; schedule(); });
  reducedMotion.addEventListener("change", () => { point = null; schedule(); });
}

export function bindHoldButton(button, {durationMs = 800, onConfirm}) {
  let frame = 0;
  let start = 0;
  let held = null;
  const progress = value => button.style.setProperty("--hold-progress", value);

  function cancel() {
    cancelAnimationFrame(frame);
    frame = 0;
    held = null;
    button.classList.remove("holding");
    progress(0);
  }

  function tick(now) {
    if (!button.isConnected || button.disabled || button.closest(".drawer:not(.is-open)")) return cancel();
    const fraction = Math.min(1, (now - start) / durationMs);
    if (!reducedMotion.matches) progress(fraction);
    if (fraction < 1) frame = requestAnimationFrame(tick);
    else {
      cancel();
      onConfirm();
    }
  }

  function begin(input) {
    if (held !== null || button.disabled) return;
    held = input;
    start = performance.now();
    button.classList.add("holding");
    frame = requestAnimationFrame(tick);
  }

  button.addEventListener("pointerdown", event => {
    if (!event.isPrimary || event.button !== 0) return;
    button.focus();
    if (event.isTrusted) button.setPointerCapture(event.pointerId);
    begin(event.pointerId);
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    button.addEventListener(name, event => { if (held === event.pointerId) cancel(); });
  }
  button.addEventListener("blur", cancel);
  button.addEventListener("keydown", event => {
    if (![" ", "Enter"].includes(event.key)) return;
    event.preventDefault();
    if (!event.repeat) begin(event.key);
  });
  button.addEventListener("keyup", event => {
    if (held === event.key) cancel();
  });
  return cancel;
}

export function createInkSwitch({checked, label, name, onChange}) {
  const button = document.createElement("button");
  button.type = "button";
  button.name = name;
  button.className = "ink-switch";
  button.setAttribute("role", "switch");
  button.setAttribute("aria-checked", String(checked));
  const text = document.createElement("span");
  text.textContent = label;
  const track = document.createElement("span");
  track.className = "ink-track";
  track.setAttribute("aria-hidden", "true");
  button.append(text, track);
  button.addEventListener("click", () => {
    const next = button.getAttribute("aria-checked") !== "true";
    button.setAttribute("aria-checked", String(next));
    onChange(next);
  });
  return button;
}

export function sampleAmbientTint(img) {
  try {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 12;
    const context = canvas.getContext("2d", {willReadFrequently: true});
    context.drawImage(img, 0, 0, 12, 12);
    const {data} = context.getImageData(0, 0, 12, 12);
    const channels = [0, 0, 0];
    let total = 0;
    for (let index = 0; index < data.length; index += 4) {
      const color = data.subarray(index, index + 3);
      const saturation = (Math.max(...color) - Math.min(...color)) / 255;
      const weight = data[index + 3] / 255 * (0.12 + saturation);
      for (let channel = 0; channel < 3; channel += 1) channels[channel] += color[channel] * weight;
      total += weight;
    }
    return total ? channels.map(sum => Math.round(sum / total)).join(" ") : null;
  } catch {
    return null;
  }
}

export function ringMarkup() {
  return '<svg class="progress-ring" aria-hidden="true" viewBox="0 0 24 24" fill="none">' +
    '<circle class="ring-track" cx="12" cy="12" r="8" />' +
    '<circle class="ring-meter" cx="12" cy="12" r="8" pathLength="1" />' +
    '<path class="ring-check" d="m7.5 12 3 3 6-6" pathLength="1" /></svg>';
}

export function updateRing(button, state = "", fraction = null) {
  button.dataset.ring = state;
  button.dataset.determinate = String(Number.isFinite(fraction));
  button.style.setProperty("--ring-value", Number.isFinite(fraction) ? Math.max(0, Math.min(1, fraction)) : 0.28);
}
