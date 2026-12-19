(() => {
  const dialog = document.createElement("dialog");
  dialog.id = "studioGuide";
  dialog.setAttribute("aria-labelledby", "guideTitle");
  document.body.append(dialog);
  const find = (selector) => dialog.querySelector(selector);
  let loading;

  async function loadGuide() {
    const response = await fetch("/assets/guide.html");
    if (!response.ok) throw new Error("Guide unavailable");
    dialog.innerHTML = await response.text();
    const chapters = Array.from(dialog.querySelectorAll("article"));
    const search = find("input");
    const nav = find("nav");
    const previous = find("[data-prev]");
    const next = find("[data-next]");
    for (const link of dialog.querySelectorAll("a")) {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    for (const example of dialog.querySelectorAll("[data-copy]")) {
      const label = document.createElement("div");
      label.className = "row";
      label.textContent = example.dataset.copy;
      const copy = document.createElement("button");
      copy.textContent = "Copy";
      copy.setAttribute("aria-live", "polite");
      copy.setAttribute("aria-label", "Copy " + example.dataset.copy);
      copy.onclick = async () => {
        try {
          await navigator.clipboard.writeText(example.textContent.trim().replace(/\s+/g, " "));
          copy.textContent = "Copied";
        } catch {
          const range = document.createRange();
          range.selectNodeContents(example);
          window.getSelection().removeAllRanges();
          window.getSelection().addRange(range);
          copy.textContent = "Select & copy";
        }
        setTimeout(() => (copy.textContent = "Copy"), 2000);
      };
      label.append(copy);
      example.before(label);
    }
    const buttons = chapters.map((chapter) => {
      const button = document.createElement("button");
      button.textContent = chapter.dataset.title;
      button.dataset.chapter = chapter.id;
      nav.append(button);
      return button;
    });
    function filter() {
      const terms = search.value.toLowerCase().trim().split(/\s+/);
      chapters.forEach((chapter, i) => {
        const content = (chapter.dataset.title + " " + chapter.textContent).toLowerCase();
        buttons[i].hidden = !terms.every((term) => content.includes(term));
      });
      find('[role="status"]').hidden = buttons.some((b) => !b.hidden);
    }
    search.oninput = filter;
    search.onkeydown = (e) => {
      if (e.key !== "Enter") return;
      const results = buttons.filter((button) => !button.hidden);
      const query = search.value.toLowerCase().trim();
      const titleMatch = results.find((button) => button.textContent.toLowerCase().includes(query));
      const headingMatch = chapters.find(
        (chapter, i) =>
          !buttons[i].hidden &&
          Array.from(chapter.querySelectorAll("h2,h3")).some((heading) =>
            heading.textContent.toLowerCase().includes(query),
          ),
      );
      if (titleMatch) titleMatch.click();
      else if (headingMatch) show(headingMatch.id);
      else results[0]?.click();
    };
    function show(id) {
      const index = chapters.findIndex((c) => c.id === id);
      if (index < 0) return;
      search.value = "";
      filter();
      chapters.forEach((c, i) => {
        c.hidden = i !== index;
        if (i === index) buttons[i].setAttribute("aria-current", "page");
        else buttons[i].removeAttribute("aria-current");
      });
      previous.hidden = index === 0;
      next.hidden = index === chapters.length - 1;
      if (index > 0) {
        previous.textContent = "← " + chapters[index - 1].dataset.title;
        previous.dataset.chapter = chapters[index - 1].id;
      }
      if (index < chapters.length - 1) {
        next.textContent = chapters[index + 1].dataset.title + " →";
        next.dataset.chapter = chapters[index + 1].id;
      }
      if (!dialog.open) dialog.showModal();
      const heading = chapters[index].querySelector("h2");
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      find(".guideReader").scrollTop = 0;
      buttons[index].scrollIntoView({ block: "nearest", inline: "nearest" });
    }
    find("[data-close]").onclick = () => dialog.close();
    dialog.onclick = (e) => {
      const button = e.target.closest("[data-chapter]");
      if (button) show(button.dataset.chapter);
    };
    return show;
  }

  function profileSummary() {
    const profile = state.config?.profiles[selectedProfile];
    const panel = find(".profileCheck");
    panel.hidden = !profile;
    if (!profile) return;
    const workers = profile.workers.map((key) => state.config.roles[key]).filter((role) => role.enabled);
    const canEdit = workers.some((role) => role.sandbox === "workspace-write");
    const draft = !document.getElementById("draftNote").hidden;
    panel.querySelector("strong").textContent =
      profile.name + " · " + (draft ? "Unsaved profile settings" : "Selected profile");
    panel.querySelector("p").textContent =
      workers.length +
      " enabled " +
      (workers.length === 1 ? "worker" : "workers") +
      ". " +
      (canEdit
        ? "This profile can edit files. Check the plan to see which worker gets the change."
        : "This profile is read-only. For edits, select a profile with a workspace-write worker or add one here.") +
      (draft ? " Save your changes before launching." : "");
  }

  document.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-guide]");
    if (!button) return;
    try {
      loading ??= loadGuide();
      const show = await loading;
      profileSummary();
      show(button.dataset.guide);
    } catch (error) {
      loading = undefined;
      console.error(error);
      alert("Unable to open the guide. Check your local Studio server and try again.");
    }
  });
})();
