/* Xiaomi Vacuum Map card: shows the add-on's Mi Home-style panel inside a Lovelace dashboard.
 *
 *   type: custom:xiaomi-vacuum-card
 *   device: "441961054"      # optional: the vacuum's did, to open it directly
 *   height: 780              # optional, pixels
 *   addon: xiaomi_map_view   # optional: slug suffix of the add-on
 *
 * It asks Home Assistant for an ingress session (the same thing the sidebar panel does) and opens the add-on in an
 * iframe, so it needs an administrator account and the add-on running. Nothing is sent anywhere else.
 */
class XiaomiVacuumCard extends HTMLElement {
  setConfig(config) {
    this._config = { height: 780, addon: "xiaomi_map_view", ...config };
    this._render();
  }
  set hass(hass) {
    this._hass = hass;
    if (this._root && this.isConnected) this._start();
  }
  getCardSize() { return Math.round((this._config?.height || 780) / 50); }
  static getStubConfig() { return {}; }

  disconnectedCallback() { clearInterval(this._timer); this._timer = null; this._started = false; }
  connectedCallback() { if (this._hass && this._root) this._start(); }

  _render() {
    if (!this._root) {
      this._root = document.createElement("ha-card");
      this._root.style.cssText = "overflow:hidden;position:relative";
      this._msg = document.createElement("div");
      this._msg.style.cssText = "padding:16px;color:var(--secondary-text-color)";
      this._frame = document.createElement("iframe");
      this._frame.style.cssText = "border:0;width:100%;display:none;background:#f6f6f6";
      this._frame.setAttribute("allow", "fullscreen");
      this._root.append(this._msg, this._frame);
      this.attachShadow({ mode: "open" }).append(this._root);
    }
    this._frame.style.height = this._config.height + "px";
  }

  async _start() {
    if (this._started) return;
    this._started = true;
    this._msg.textContent = "Connecting to the add-on…";
    try {
      const base = await this._ingressUrl();
      await this._session();
      this._timer = setInterval(() => this._session().catch(() => {}), 60 * 1000);
      const hash = this._config.device ? "#/d/" + encodeURIComponent(this._config.device) : "";
      this._frame.src = base.replace(/\/?$/, "/") + hash;
      this._frame.style.display = "block";
      this._msg.style.display = "none";
    } catch (e) {
      this._started = false;
      this._msg.style.display = "block";
      this._msg.textContent = "Could not open the add-on: " + (e && e.message ? e.message : e) +
        ". It must be installed and running, and you must be an administrator.";
    }
  }

  async _ingressUrl() {
    const sup = (endpoint, method = "get") => this._hass.callWS({ type: "supervisor/api", endpoint, method });
    const list = await sup("/addons");
    const addons = (list && list.addons) || [];
    const hit = addons.find(a => a.slug === this._config.addon || a.slug.endsWith("_" + this._config.addon));
    if (!hit) throw new Error("add-on '" + this._config.addon + "' not found");
    if (hit.state !== "started") throw new Error("the add-on isn't running");
    const info = await sup("/addons/" + hit.slug + "/info");
    if (!info.ingress_url) throw new Error("the add-on has no ingress URL");
    return info.ingress_url;
  }

  async _session() {
    const r = await this._hass.callWS({ type: "supervisor/api", endpoint: "/ingress/session", method: "post" });
    const session = r && r.session;
    if (!session) throw new Error("no ingress session");
    document.cookie = "ingress_session=" + encodeURIComponent(session) + ";path=/api/hassio_ingress/;SameSite=Strict" +
      (location.protocol === "https:" ? ";Secure" : "");
  }
}
customElements.define("xiaomi-vacuum-card", XiaomiVacuumCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "xiaomi-vacuum-card", name: "Xiaomi Vacuum Map", description: "Mi Home-style vacuum panel from the Xiaomi Vacuum Map add-on" });
