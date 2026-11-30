/*
 * HospitalityOS website chat - the snippet a hotel pastes into its own site.
 *
 *   <script src="https://YOUR-DOMAIN/embed.js" data-hotel-id="12" async></script>
 *
 * Optional attributes:
 *   data-label="Ask us anything"   button text (default "Chat with us")
 *   data-color="#0b6e4f"           button colour (default blue)
 *   data-position="left"           bottom-left instead of bottom-right
 *
 * What it does: draws one button, and on the first click opens the guest
 * widget (/widget) in an iframe served from OUR domain. Nothing from the
 * hotel's page is read and nothing is written to it beyond these two
 * elements; the conversation, its token and every API call live inside the
 * iframe, on our origin. The iframe is created lazily, so a visitor who
 * never opens the chat costs the hotel's page one small script and nothing
 * else.
 *
 * Plain ES5 and no dependencies on purpose: this runs on websites we do not
 * control, built with tools we cannot predict.
 */
(function () {
  "use strict";

  // Pasted twice (a theme header and a plugin, say)? Mount once.
  if (window.__hospitalityosChat) return;
  window.__hospitalityosChat = true;

  var script =
    document.currentScript ||
    document.querySelector('script[src*="embed.js"][data-hotel-id]');
  if (!script) return;

  var hotelId = parseInt(script.getAttribute("data-hotel-id"), 10);
  if (!(hotelId > 0)) {
    if (window.console) {
      console.warn("HospitalityOS chat: data-hotel-id is missing or invalid.");
    }
    return;
  }

  var origin = new URL(script.src, window.location.href).origin;
  var label = script.getAttribute("data-label") || "Chat with us";
  var color = script.getAttribute("data-color") || "#1f6feb";
  var side = script.getAttribute("data-position") === "left" ? "left" : "right";
  var OPEN_KEY = "hospitalityos.open." + hotelId;
  var PANEL_ID = "hospitalityos-chat-panel";

  // --- elements -------------------------------------------------------------

  var button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-controls", PANEL_ID);
  setStyle(button, {
    position: "fixed",
    bottom: "20px",
    zIndex: "2147483000",
    padding: "12px 18px",
    border: "0",
    borderRadius: "999px",
    background: color,
    color: "#fff",
    font: "600 15px/1.2 system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
    boxShadow: "0 6px 20px rgba(0,0,0,.2)",
    cursor: "pointer",
  });
  button.style[side] = "20px";

  var panel = document.createElement("div");
  panel.id = PANEL_ID;
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Hotel chat");
  setStyle(panel, {
    position: "fixed",
    zIndex: "2147483001",
    display: "none",
    background: "#fff",
    overflow: "hidden",
    boxShadow: "0 12px 40px rgba(0,0,0,.25)",
  });

  var iframe = null;

  // --- layout: a floating panel on desktop, the whole screen on a phone ------

  // screen.width as well as innerWidth: a hotel site without a viewport
  // meta tag reports a ~980px layout width even on a phone, and a 380px
  // floating panel on that is unusable once the browser scales it down.
  function isSmall() {
    var w = window.innerWidth;
    if (window.screen && window.screen.width) w = Math.min(w, window.screen.width);
    return w < 520;
  }

  function layout() {
    var small = isSmall();
    if (small) {
      setStyle(panel, {
        top: "0", bottom: "0", left: "0", right: "0",
        width: "100%", height: "100%", borderRadius: "0",
      });
    } else {
      setStyle(panel, {
        top: "auto", bottom: "84px", left: "auto", right: "auto",
        width: "380px", height: "min(620px, calc(100vh - 110px))",
        borderRadius: "14px",
      });
      panel.style[side] = "20px";
    }
  }

  // --- open / close -----------------------------------------------------------

  function open() {
    if (!iframe) {
      iframe = document.createElement("iframe");
      iframe.src = origin + "/widget?hotel=" + hotelId + "&embed=1";
      iframe.title = "Hotel chat assistant";
      iframe.setAttribute("allow", "clipboard-write");
      setStyle(iframe, { width: "100%", height: "100%", border: "0", display: "block" });
      panel.appendChild(iframe);
    }
    layout();
    panel.style.display = "block";
    button.style.display = isSmall() ? "none" : "block";
    button.setAttribute("aria-expanded", "true");
    remember(true);
    try { iframe.focus(); } catch (e) { /* not focusable yet */ }
  }

  function close() {
    panel.style.display = "none";
    button.style.display = "block";
    button.setAttribute("aria-expanded", "false");
    remember(false);
    button.focus();
  }

  // Reopen on the next page if the guest left it open, so moving from the
  // home page to "Rooms" does not appear to hang up on them. The widget
  // itself restores the conversation.
  function remember(isOpen) {
    try {
      if (isOpen) window.sessionStorage.setItem(OPEN_KEY, "1");
      else window.sessionStorage.removeItem(OPEN_KEY);
    } catch (e) { /* storage blocked: it just will not reopen */ }
  }

  function wasOpen() {
    try { return window.sessionStorage.getItem(OPEN_KEY) === "1"; }
    catch (e) { return false; }
  }

  button.addEventListener("click", function () {
    if (panel.style.display === "block") close();
    else open();
  });

  // The close button and Escape live inside the iframe. Accept the message
  // only from our own origin and only from our own frame, so another script
  // on the hotel's page cannot drive this.
  window.addEventListener("message", function (event) {
    if (event.origin !== origin) return;
    if (!iframe || event.source !== iframe.contentWindow) return;
    if (event.data && event.data.type === "hospitalityos:close") close();
  });

  // Re-layout only: calling open() here would steal focus on every resize,
  // including the one a phone keyboard causes while the guest is typing.
  window.addEventListener("resize", function () {
    if (panel.style.display !== "block") return;
    layout();
    button.style.display = isSmall() ? "none" : "block";
  });

  // --- mount ------------------------------------------------------------------

  function mount() {
    document.body.appendChild(panel);
    document.body.appendChild(button);
    if (wasOpen()) open();
  }

  function setStyle(el, styles) {
    for (var key in styles) {
      if (Object.prototype.hasOwnProperty.call(styles, key)) el.style[key] = styles[key];
    }
  }

  if (document.body) mount();
  else document.addEventListener("DOMContentLoaded", mount);
})();
