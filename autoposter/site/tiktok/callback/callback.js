// Show TikTok's OAuth result locally. Nothing is stored or sent over the network.
(function () {
  var params = new URLSearchParams(window.location.search);
  var code = params.get("code");
  var error = params.get("error") || params.get("error_description");
  // Remove the code from the address bar and browser history.
  if (window.location.search) history.replaceState(null, "", window.location.pathname);

  var show = function (id) { document.getElementById(id).hidden = false; };
  var title = document.getElementById("title");
  if (code) {
    title.textContent = "tiktok connected ♡";
    document.getElementById("code").textContent = code;
    show("ok");
    var btn = document.getElementById("copy");
    btn.addEventListener("click", function () {
      navigator.clipboard.writeText(code).then(function () {
        btn.textContent = "copied ✓";
        setTimeout(function () { btn.textContent = "copy"; }, 1800);
      }, function () { btn.textContent = "select it ↑"; });
    });
  } else if (error) {
    title.textContent = "connection cancelled";
    document.getElementById("errtext").textContent = error;
    show("err");
  } else {
    title.textContent = "tiktok callback";
    show("none");
  }
})();
