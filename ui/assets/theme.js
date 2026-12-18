// Apply before first paint so reloading a dark workspace never flashes the light theme.
(() => {
  const themes = {
    Studio: ["#6245e8", "#a48bff", "#6769cb"],
    Graphite: ["#414750", "#cbd0db", "#808080"],
    Ocean: ["#1663d6", "#61baff", "#147aea"],
    Forest: ["#00785f", "#44d8a3", "#10996e"],
    Sunset: ["#bc4918", "#ff995e", "#e27639"],
    Rose: ["#bf326f", "#ff86bc", "#e44988"],
  };
  const key = "studio.appearance.v1";
  const system = matchMedia("(prefers-color-scheme: dark)");
  const root = document.documentElement;
  const valid = (color) => /^#[0-9a-f]{6}$/i.test(color);
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(key));
  } catch {}
  const prefs = {
    mode: ["light", "dark", "system"].includes(saved?.mode) ? saved.mode : "system",
    theme: Object.hasOwn(themes, saved?.theme) ? saved.theme : "Studio",
    accent: valid(saved?.accent) ? saved.accent : null,
    tint: valid(saved?.tint) ? saved.tint : null,
  };

  function luminance(hex) {
    const [r, g, b] = hex
      .slice(1)
      .match(/../g)
      .map((pair) => {
        const v = parseInt(pair, 16) / 255;
        return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
      });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }

  function apply() {
    const dark = prefs.mode === "system" ? system.matches : prefs.mode === "dark";
    const palette = themes[prefs.theme];
    const accent = prefs.accent || palette[+dark];
    const tint = prefs.tint || palette[2];
    const lightButton = luminance(accent) > 0.16;
    root.dataset.scheme = dark ? "dark" : "light";
    root.style.colorScheme = root.dataset.scheme;
    root.style.setProperty("--button", accent);
    root.style.setProperty("--button-text", lightButton ? "#101118" : "#ffffff");
    root.style.setProperty("--tint", tint);
    // Adjust small accent text independently of the selected button color.
    const needsContrast = dark ? luminance(accent) < 0.34 : luminance(accent) > 0.15;
    root.style.setProperty(
      "--accent",
      needsContrast ? `color-mix(in srgb,${accent} 38%,${dark ? "white" : "black"})` : accent,
    );
    const panel = document.getElementById("appearance");
    if (!panel) return;
    panel
      .querySelectorAll("[data-mode]")
      .forEach((el) => el.setAttribute("aria-pressed", el.dataset.mode === prefs.mode));
    panel.querySelectorAll("[data-theme]").forEach((el) => {
      el.setAttribute("aria-pressed", el.dataset.theme === prefs.theme && !prefs.accent && !prefs.tint);
      el.style.setProperty("--sample", themes[el.dataset.theme][+dark]);
    });
    document.getElementById("accentColor").value = accent;
    document.getElementById("tintColor").value = tint;
  }
  function update(changes) {
    Object.assign(prefs, changes);
    apply();
    try {
      localStorage.setItem(key, JSON.stringify(prefs));
    } catch {}
  }
  apply();
  system.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => {
    const presets = document.getElementById("presets");
    for (const [name, colors] of Object.entries(themes)) {
      const button = document.createElement("button");
      button.dataset.theme = name;
      button.style.setProperty("--preview", colors[2]);
      button.innerHTML = `<span><svg class="ico" aria-hidden="true"><use href="/assets/icons.svg#check"/></svg></span>${name}`;
      button.onclick = () => update({ theme: name, accent: null, tint: null });
      presets.append(button);
    }
    document
      .querySelectorAll("[data-mode]")
      .forEach((el) => (el.onclick = () => update({ mode: el.dataset.mode })));
    document.getElementById("accentColor").oninput = (e) => update({ accent: e.target.value });
    document.getElementById("tintColor").oninput = (e) => update({ tint: e.target.value });
    document.getElementById("resetColors").onclick = () => update({ accent: null, tint: null });
    apply();
  });
})();
