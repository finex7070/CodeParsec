// Settings page: every change is saved at once, without a button and without reloading the page.
(function () {
  var grid = document.querySelector(".settings-grid");
  if (!grid) { return; }
  var level = grid.getAttribute("data-scope") ? "project" : "global";

  function post(data) {
    return fetch("/ui/action", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams(data).toString()
    }).then(function (r) { return r.json(); });
  }

  function flash(form, text, bad) {
    var el = form.querySelector(".saved");
    el.textContent = text;
    el.className = "saved" + (bad ? " bad" : " ok");
    clearTimeout(el._timer);
    if (!bad) { el._timer = setTimeout(function () { el.textContent = ""; }, 1800); }
  }

  function markOwn(form, from) {
    var source = form.querySelector(".source");
    var own = from === "claude code" ? "Claude Code" : level;    // the compaction window lives in Claude Code's settings
    source.textContent = own;
    source.className = "source s-" + (from === "claude code" ? "claude-code" : level);
    if (!form.querySelector(".reset")) {
      var reset = document.createElement("button");
      reset.type = "button";
      reset.className = "reset";
      reset.textContent = "reset";
      reset.setAttribute("data-name", form.getAttribute("data-name"));
      reset.title = "Remove the " + level + " value";
      source.after(reset);
    }
  }

  function save(form) {
    var data = new FormData(form);
    var box = form.querySelector("input[type=checkbox]");
    if (box) { data.set("value", box.checked ? "on" : "off"); }
    post(data).then(function (res) {
      if (res.ok) { markOwn(form, res.source); flash(form, "saved"); }
      else { flash(form, res.error || "not saved", true); }
    }).catch(function () { flash(form, "not saved", true); });
  }

  grid.addEventListener("change", function (event) {
    var form = event.target.closest("form.setting");
    if (form) { save(form); }
  });
  grid.addEventListener("submit", function (event) {
    event.preventDefault();
    save(event.target);
  });
  grid.addEventListener("click", function (event) {
    var button = event.target.closest(".reset");
    if (!button) { return; }
    var form = button.closest("form.setting");
    post({ do: "config.unset", scope: grid.getAttribute("data-scope"), name: button.getAttribute("data-name"), ajax: "1" })
      .then(function (res) {
        if (res.ok) { window.location.reload(); } else { flash(form, res.error || "not reset", true); }
      });
  });
})();
