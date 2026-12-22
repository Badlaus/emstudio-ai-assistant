/*! mom3d-plugin.js 0.4.0 | mom3d Studio plugin API 0.1 | frame side of the bridge */
/*
 * The window of a plugin is one HTML document the studio assembles from the
 * plugin's files and shows in a sandboxed iframe with an opaque origin
 * (contract E1, sections 2 and 3). This file is listed first in
 * `windows[].scripts`; the studio inlines it at the end of <body>, so it is a
 * plain script: no modules, no bundler, one global `mom3d`.
 *
 * The bridge. After the frame's first `load` the studio posts, once,
 * {"mom3d": "hello", "api", "plugin", "window"} with a MessagePort. Only a
 * hello from `parent` that carries a port is taken; after it the window talks
 * over that port only. Calls made before the handshake wait in a queue and
 * leave right after it, behind the SDK's own `host.info`.
 *
 * What the SDK does by itself once connected:
 *  - calls `host.info`, keeps the answer in `mom3d.info`, writes the theme
 *    tokens as CSS custom properties on <html>, sets `data-theme`,
 *    `color-scheme` and `lang`, and does it again on `theme.changed` and
 *    `lang.changed` (before the window's own listeners run);
 *  - reports the height of <html> as `window.resize` from a ResizeObserver,
 *    once per animation frame (a 100 ms timer stands in when frames do not
 *    run, as in a hidden tab), only when the height changed;
 *  - forwards Ctrl+K (command palette) and Escape (close the window) as
 *    `keys.forward`, unless the window's own handler called preventDefault.
 *
 * Storage. The frame's origin is opaque: the browser's own stores (local and
 * session storage, IndexedDB, cookies) throw SecurityError. Keep state with
 * the studio's methods storage.get and storage.set (permission "storage").
 */
(function (global) {
  "use strict";

  if (global.mom3d && global.mom3d.__sdk) {
    return; // listed twice: the first copy owns the bridge
  }

  var SDK_VERSION = "0.4.0";
  var API_VERSION = "0.1";
  var KEYS = { KeyK: true, Escape: true };

  var doc = global.document;
  var hostWindow = global.parent;
  var port = null;
  var nextId = 1;
  var pending = {};
  var queue = [];
  var listeners = {};
  var appliedTokens = [];
  var resolveReady = null;
  var lastHeight = -1;
  var frameRequest = null;
  var frameTimer = null;

  var client = {
    __sdk: SDK_VERSION,
    version: SDK_VERSION,
    api: API_VERSION,
    ready: null,
    hello: null,
    info: null,
    call: call,
    on: on,
    off: off
  };
  client.ready = new Promise(function (resolve) {
    resolveReady = resolve;
  });

  function makeError(code, message, method) {
    var err = new Error(message || code);
    err.name = "Mom3dError";
    err.code = code;
    err.method = method;
    return err;
  }

  function report(what, err) {
    if (global.console && global.console.error) {
      global.console.error("mom3d: " + what, err);
    }
  }

  // ---- calls -------------------------------------------------------------

  function call(method, params) {
    return new Promise(function (resolve, reject) {
      if (typeof method !== "string" || !method) {
        reject(makeError("bad_params", "method must be a non-empty string", String(method)));
        return;
      }
      var entry = {
        method: method,
        params: params === undefined || params === null ? {} : params,
        resolve: resolve,
        reject: reject
      };
      if (port) {
        send(entry);
      } else {
        queue.push(entry);
      }
    });
  }

  function send(entry) {
    var id = nextId++;
    pending[id] = entry;
    try {
      port.postMessage({ t: "call", id: id, method: entry.method, params: entry.params });
    } catch (err) {
      // DataCloneError: a function, a DOM node or the like in params.
      delete pending[id];
      entry.reject(makeError("bad_params", "params cannot be sent: " + (err && err.message), entry.method));
    }
  }

  function notify(method, params) {
    if (!port) {
      return;
    }
    try {
      port.postMessage({ t: "notify", method: method, params: params });
    } catch (err) {
      report("notify " + method + " failed", err);
    }
  }

  // ---- events ------------------------------------------------------------

  function on(name, fn) {
    if (typeof fn !== "function") {
      throw new TypeError("mom3d.on: the listener must be a function");
    }
    (listeners[name] || (listeners[name] = [])).push(fn);
    return function () {
      off(name, fn);
    };
  }

  function off(name, fn) {
    var list = listeners[name];
    if (!list) {
      return;
    }
    for (var i = 0; i < list.length; i++) {
      if (list[i] === fn) {
        list.splice(i, 1);
        return;
      }
    }
  }

  function dispatch(name, data) {
    var list = (listeners[name] || []).slice();
    for (var i = 0; i < list.length; i++) {
      try {
        list[i](data);
      } catch (err) {
        report("listener of " + name + " threw", err);
      }
    }
  }

  // ---- theme and language ------------------------------------------------

  function applyTokens(tokens) {
    if (!tokens || typeof tokens !== "object") {
      return;
    }
    var style = doc.documentElement.style;
    var next = [];
    for (var key in tokens) {
      if (!Object.prototype.hasOwnProperty.call(tokens, key)) {
        continue;
      }
      var value = tokens[key];
      if (typeof value !== "string" && typeof value !== "number") {
        continue;
      }
      var name = key.indexOf("--") === 0 ? key : "--" + key;
      style.setProperty(name, String(value));
      next.push(name);
    }
    for (var i = 0; i < appliedTokens.length; i++) {
      if (next.indexOf(appliedTokens[i]) < 0) {
        style.removeProperty(appliedTokens[i]);
      }
    }
    appliedTokens = next;
  }

  function applyTheme(theme, tokens) {
    applyTokens(tokens);
    if (typeof theme === "string" && theme) {
      var root = doc.documentElement;
      root.setAttribute("data-theme", theme);
      // Native controls (select lists, scroll bars) follow the studio's theme.
      root.style.setProperty("color-scheme", theme === "dark" || theme === "light" ? theme : "normal");
    }
  }

  function applyLang(lang) {
    if (typeof lang === "string" && lang) {
      doc.documentElement.setAttribute("lang", lang);
    }
  }

  function takeInfo(info) {
    if (!info || typeof info !== "object") {
      return;
    }
    client.info = info;
    applyTheme(info.theme, info.tokens);
    applyLang(info.lang);
  }

  function onEvent(name, data) {
    var info = client.info;
    if (name === "theme.changed" && data) {
      if (info) {
        info.theme = data.theme;
        info.tokens = data.tokens;
      }
      applyTheme(data.theme, data.tokens);
    } else if (name === "lang.changed" && data) {
      if (info) {
        info.lang = data.lang;
      }
      applyLang(data.lang);
    }
    dispatch(name, data);
  }

  // ---- the port ----------------------------------------------------------

  function onPortMessage(e) {
    var m = e.data;
    if (!m || typeof m !== "object") {
      return;
    }
    if (m.t === "result" || m.t === "error") {
      var entry = pending[m.id];
      if (!entry) {
        return;
      }
      delete pending[m.id];
      if (m.t === "result") {
        if (entry.method === "host.info") {
          takeInfo(m.result);
        }
        entry.resolve(m.result);
      } else {
        entry.reject(makeError(m.code || "failed", m.message, entry.method));
      }
    } else if (m.t === "event" && typeof m.name === "string") {
      onEvent(m.name, m.data);
    }
  }

  function onWindowMessage(e) {
    if (port || e.source !== hostWindow) {
      return;
    }
    var hello = e.data;
    if (!hello || typeof hello !== "object" || hello.mom3d !== "hello") {
      return;
    }
    var p = e.ports && e.ports[0];
    if (!p) {
      return;
    }
    port = p;
    global.removeEventListener("message", onWindowMessage);
    port.onmessage = onPortMessage; // assigning onmessage starts the port
    client.hello = hello;
    if (hello.api !== API_VERSION && global.console && global.console.warn) {
      global.console.warn("mom3d: the studio speaks API " + hello.api + ", this SDK " + API_VERSION);
    }
    send({
      method: "host.info",
      params: {},
      resolve: function () {},
      reject: function (err) {
        report("host.info failed", err);
      }
    });
    var waiting = queue;
    queue = [];
    for (var i = 0; i < waiting.length; i++) {
      send(waiting[i]);
    }
    resolveReady(hello);
    scheduleResize();
  }

  // ---- height ------------------------------------------------------------

  function measure() {
    return Math.ceil(doc.documentElement.getBoundingClientRect().height);
  }

  function flushResize() {
    if (frameRequest !== null && typeof global.cancelAnimationFrame === "function") {
      global.cancelAnimationFrame(frameRequest);
    }
    if (frameTimer !== null) {
      global.clearTimeout(frameTimer);
    }
    frameRequest = null;
    frameTimer = null;
    if (!port) {
      return;
    }
    var height = measure();
    // 0 means a document not laid out yet; a frame shrunk to 0 px may never
    // be laid out again, so that height is never reported.
    if (!(height >= 1) || height === lastHeight) {
      return;
    }
    lastHeight = height;
    notify("window.resize", { height: height });
  }

  function scheduleResize() {
    if (frameRequest !== null || frameTimer !== null) {
      return;
    }
    if (typeof global.requestAnimationFrame === "function") {
      frameRequest = global.requestAnimationFrame(flushResize);
    }
    frameTimer = global.setTimeout(flushResize, 100);
  }

  // ---- keys --------------------------------------------------------------

  function onKeyDown(e) {
    if (!port || e.defaultPrevented || e.repeat || e.isComposing || !KEYS[e.code]) {
      return;
    }
    var ctrl = !!(e.ctrlKey || e.metaKey);
    var shift = !!e.shiftKey;
    var alt = !!e.altKey;
    if (shift || alt) {
      return;
    }
    if (e.code === "KeyK" && !ctrl) {
      return;
    }
    if (e.code === "Escape" && ctrl) {
      return;
    }
    if (e.code === "KeyK") {
      e.preventDefault(); // the browser's own Ctrl+K would take the focus away
    }
    notify("keys.forward", { code: e.code, ctrl: ctrl, shift: shift, alt: alt });
  }

  // ---- start -------------------------------------------------------------

  global.mom3d = client;
  global.addEventListener("message", onWindowMessage);
  global.addEventListener("keydown", onKeyDown);
  if (typeof global.ResizeObserver === "function") {
    new global.ResizeObserver(scheduleResize).observe(doc.documentElement);
  } else {
    global.addEventListener("resize", scheduleResize);
    global.addEventListener("load", scheduleResize);
  }
  if (hostWindow === global && global.console && global.console.warn) {
    global.console.warn("mom3d: this page is not inside a studio window; calls wait for the studio");
  }
})(typeof window !== "undefined" ? window : this);
