(function () {
  var meta = document.querySelector('meta[name="color-scheme"]');
  if (!meta) return;
  try {
    var saved = localStorage.getItem("sam_color_scheme");
    if (saved === "light" || saved === "dark") {
      meta.content = saved;
    }
  } catch (_) {
    // Storage unavailable; follow system color scheme.
  }
})();
