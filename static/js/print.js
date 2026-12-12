// Print pages: open the browser's print dialog when the page has loaded (and on the button).
document.addEventListener("DOMContentLoaded", function () {
  var button = document.getElementById("print-now");
  if (button) { button.addEventListener("click", function () { window.print(); }); }
  if (document.body.dataset.autoprint === "1") { window.print(); }
});
