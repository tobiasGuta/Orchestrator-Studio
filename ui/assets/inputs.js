// Native maxlength clips pasted text before input events can report the excess.
function countCharacters(field, limit) {
  if (!limit || field.dataset.counted) return;
  field.dataset.counted = "true";
  field.removeAttribute("maxlength");
  const counter = document.createElement("small");
  counter.id = (field.id || field.form.id + "-" + field.name) + "-count";
  counter.setAttribute("role", "status");
  field.setAttribute("aria-describedby", counter.id);
  field.after(counter);
  const update = () => {
    const length = Array.from(field.value).length;
    const excess = length - limit;
    const error = excess > 0 ? "Remove " + excess.toLocaleString() + " characters to continue." : "";
    counter.textContent = length.toLocaleString() + " / " + limit.toLocaleString() + " characters " +
      (error || (length >= limit * .9 ? "· Near limit" : ""));
    counter.className = error ? "err" : length >= limit * .9 ? "warn" : "";
    field.setCustomValidity(error);
    field.setAttribute("aria-invalid", String(Boolean(error)));
  };
  field.addEventListener("input", update);
  update();
}
function countFields(form) {
  for (const field of form.querySelectorAll("textarea[maxlength]"))
    countCharacters(field, field.maxLength);
}
