// Minimal Streamlit custom-component protocol (no build step). Only receives render args and reports frame
// height. It NEVER sends chat content back to Python (no setComponentValue with user data).
(function () {
  const listeners = [];
  function post(type, data) {
    window.parent.postMessage(Object.assign({ isStreamlitMessage: true, type: type }, data || {}), "*");
  }
  window.addEventListener("message", function (event) {
    const msg = event.data;
    if (!msg || msg.type !== "streamlit:render") return;
    listeners.forEach(function (fn) { fn(msg.args || {}); });
  });
  window.StreamlitBridge = {
    onRender: function (fn) { listeners.push(fn); },
    ready: function () { post("streamlit:componentReady", { apiVersion: 1 }); },
    setFrameHeight: function (h) { post("streamlit:setFrameHeight", { height: h }); },
  };
})();
