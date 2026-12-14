try {
  if (localStorage.getItem("llgt-theme") === "dark") document.documentElement.dataset.theme = "dark";
} catch {
  // Storage can be unavailable in some browser profiles.
}
