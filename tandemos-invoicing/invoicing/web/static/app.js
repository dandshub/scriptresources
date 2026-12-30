document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
    event.preventDefault();
    return;
  }
  // Stop a double click from submitting twice.
  for (const button of form.querySelectorAll("button")) button.disabled = true;
});
// Back button: the browser may restore the page with its buttons still disabled.
window.addEventListener("pageshow", () => {
  for (const button of document.querySelectorAll("button")) button.disabled = false;
});
