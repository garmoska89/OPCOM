/* =============================================================================
 * Copyright (c) 2026 Serghei Plamadeala. All rights reserved. Contact: +40 757 294 327
 * =============================================================================
 * OPCOM Entity Picker Row  (v1.3)
 * =============================================================================
 * A tiny custom Lovelace row that wraps Home Assistant's internal
 * <ha-entity-picker> widget (the same one used on the Energy dashboard) and
 * binds it to an input_text helper.
 *
 * Usage inside a `type: entities` card:
 *     - type: custom:opcom-entity-picker-row
 *       entity: input_text.opcom_discharge_switch_entity
 *       name: "Discharge switch"
 *       include_domains: [switch]       # optional -- restrict to domain(s)
 *       exclude_domains: [automation]   # optional
 *       brand_filter: true              # optional (default: true) -- limit
 *                                       # entity list to the brand currently
 *                                       # selected in input_select.opcom_inverter_type
 *                                       # (Solis -> solis_* and the shared
 *                                       # grid_time_of_use_* switches).
 *                                       # Set to false to show ALL entities
 *                                       # regardless of inverter type.
 *       filter_pattern: "^switch\\.grid_time_of_use_"
 *                                       # optional -- any entity_id regex.
 *                                       # When set, OVERRIDES brand_filter
 *                                       # with this specific regex. Useful
 *                                       # for TOU switch pickers that must
 *                                       # ALWAYS show only grid_time_of_use_*
 *                                       # entities regardless of brand.
 *
 * The selected entity_id (e.g. "switch.foo_bar") is written to the input_text
 * helper via the `input_text.set_value` service.
 *
 * File location on HA host : /config/www/opcom/opcom-entity-picker-row.js
 * Served URL               : /local/opcom/opcom-entity-picker-row.js
 * ===========================================================================*/

/* -----------------------------------------------------------------------------
 * Brand filter patterns.
 *
 * Each brand defines a list of regular expressions. An entity is considered
 * matching the brand if its entity_id matches ANY of the patterns. These are
 * conservative patterns (prefer false-positives over hiding real entities).
 *
 * Adding a new brand: add a new key here and in the input_select.
 * -------------------------------------------------------------------------- */
const BRAND_PATTERNS = {
  Solis: [
    // Any entity whose id (after the domain dot) starts with "solis"
    /^[a-z_]+\.solis[a-z0-9_]*$/i,
    // Solis integration's shared/global switches that have NO brand prefix:
    // switch.grid_time_of_use_discharge_period_1_2
    // switch.grid_time_of_use_charging_period_1
    /^switch\.grid_time_of_use_[a-z0-9_]+$/i,
  ],
  Deye: [
    // Deye integrations tend to prefix entities with "deye"
    /^[a-z_]+\.deye[a-z0-9_]*$/i,
    // Also catch sunsynk / deye-mqtt variants if present
    /^[a-z_]+\.sunsynk[a-z0-9_]*$/i,
  ],
  // "None" means no filter -- show every entity.
  None: null,
};

/* -----------------------------------------------------------------------------
 * Locate LitElement in the HA runtime.
 *
 * HA exposes Lit through its registered custom elements. We walk the prototype
 * chain of a known HA element to find the LitElement base class, then subclass
 * from it so our element participates in HA's reactive update cycle.
 *
 * Pattern used by button-card, mushroom, apexcharts-card, etc. Works across
 * HA 2022.x -> 2026.x.
 * -------------------------------------------------------------------------- */
const _resolveLit = () => {
  const probes = [
    "home-assistant-main",
    "ha-panel-lovelace",
    "hui-view",
    "hui-entities-card",
    "ha-card",
  ];
  for (const name of probes) {
    const el = customElements.get(name);
    if (!el) continue;
    let proto = el;
    while (proto && proto !== HTMLElement) {
      if (proto.finalized !== undefined || proto._$litElement$) {
        return proto;
      }
      proto = Object.getPrototypeOf(proto);
    }
  }
  return null;
};

const LitElement = _resolveLit();

if (!LitElement) {
  console.error(
    "opcom-entity-picker-row: could not locate LitElement in the HA runtime. " +
      "The file was likely loaded before HA finished booting its frontend. " +
      "Try a hard refresh (Ctrl+Shift+R)."
  );
}

/* -----------------------------------------------------------------------------
 * Minimal html`` and css`` shims that produce objects LitElement understands.
 *
 * We don't import Lit directly (that would require a module bundler). Instead
 * we produce tagged-template results in the exact shape LitElement v2+
 * expects:
 *     html``  -> { _$litType$: 1, strings, values }
 *     css``   -> { cssText, styleSheet, toString() }
 * -------------------------------------------------------------------------- */
const html = (strings, ...values) => ({
  _$litType$: 1,
  strings,
  values,
});

const css = (strings, ...values) => {
  const cssText = strings.reduce(
    (acc, s, i) => acc + s + (values[i] !== undefined ? values[i] : ""),
    ""
  );
  const result = {
    cssText,
    toString: () => cssText,
    _sheet: null,
  };
  Object.defineProperty(result, "styleSheet", {
    get() {
      if (!this._sheet && typeof CSSStyleSheet !== "undefined") {
        try {
          this._sheet = new CSSStyleSheet();
          this._sheet.replaceSync(cssText);
        } catch (_e) {
          this._sheet = null;
        }
      }
      return this._sheet;
    },
  });
  return result;
};

/* -----------------------------------------------------------------------------
 * The custom element
 * -------------------------------------------------------------------------- */
class OpcomEntityPickerRow extends (LitElement || HTMLElement) {
  static get properties() {
    return {
      hass: { attribute: false },
      _config: { state: true },
    };
  }

  setConfig(config) {
    if (!config || !config.entity) {
      throw new Error("opcom-entity-picker-row: 'entity' is required");
    }
    if (!String(config.entity).startsWith("input_text.")) {
      throw new Error(
        "opcom-entity-picker-row: 'entity' must be an input_text.* helper"
      );
    }
    this._config = config;
  }

  // Needed for the parent `type: entities` card to size this row correctly.
  getCardSize() {
    return 1;
  }

  // Build an entityFilter closure. Precedence:
  //   1. If `filter_pattern` config is set -> use it as a single regex.
  //      (Overrides brand filter -- used for TOU switch pickers that must
  //      always show only "switch.grid_time_of_use_*" entities.)
  //   2. Else if `brand_filter: false` -> no filter.
  //   3. Else -> look up BRAND_PATTERNS[current brand] and use them.
  //
  // Returns null for "no filter" (lets ha-entity-picker show everything).
  _buildBrandFilter() {
    // (1) Explicit regex overrides everything else.
    if (this._config.filter_pattern) {
      let re;
      try {
        re = new RegExp(this._config.filter_pattern, "i");
      } catch (err) {
        console.error(
          "opcom-entity-picker-row: invalid filter_pattern",
          this._config.filter_pattern,
          err
        );
        return null;
      }
      return (stateObj) =>
        !!(stateObj && stateObj.entity_id && re.test(stateObj.entity_id));
    }

    // (2) Opt-out of brand filter.
    if (this._config.brand_filter === false) return null;

    // (3) Brand-based filter from BRAND_PATTERNS.
    const brandState = this.hass.states["input_select.opcom_inverter_type"];
    const brand = brandState ? brandState.state : "None";
    const patterns = BRAND_PATTERNS[brand];
    if (!patterns) return null;

    return (stateObj) => {
      if (!stateObj || !stateObj.entity_id) return false;
      const id = stateObj.entity_id;
      for (const re of patterns) {
        if (re.test(id)) return true;
      }
      return false;
    };
  }

  render() {
    if (!this._config || !this.hass) return html``;

    const entityId = this._config.entity;
    const stateObj = this.hass.states[entityId];
    const currentValue = stateObj ? stateObj.state : "";
    const label =
      this._config.name ||
      (stateObj && stateObj.attributes && stateObj.attributes.friendly_name) ||
      entityId;

    const entityFilter = this._buildBrandFilter();

    return html`
      <div class="opcom-row">
        <div class="opcom-label" title="${entityId}">${label}</div>
        <div class="opcom-picker">
          <ha-entity-picker
            .hass=${this.hass}
            .value=${currentValue}
            .includeDomains=${this._config.include_domains}
            .excludeDomains=${this._config.exclude_domains}
            .includeDeviceClasses=${this._config.include_device_classes}
            .entityFilter=${entityFilter}
            .allowCustomEntity=${true}
            .label=${this._config.picker_label || "Select entity"}
            @value-changed=${this._onPicked}
          ></ha-entity-picker>
        </div>
      </div>
    `;
  }

  _onPicked(ev) {
    ev.stopPropagation();
    const newValue = (ev.detail && ev.detail.value) || "";
    const entityId = this._config.entity;
    const stateObj = this.hass.states[entityId];
    if (stateObj && newValue === stateObj.state) return;
    this.hass.callService("input_text", "set_value", {
      entity_id: entityId,
      value: String(newValue).slice(0, 255),
    });
  }

  static get styles() {
    return css`
      :host {
        display: block;
      }
      .opcom-row {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 6px 0;
      }
      .opcom-label {
        flex: 0 0 130px;
        min-width: 130px;
        font-size: 14px;
        color: var(--primary-text-color);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .opcom-picker {
        flex: 1 1 auto;
        min-width: 0;
      }
      ha-entity-picker {
        width: 100%;
        display: block;
      }
    `;
  }
}

if (!customElements.get("opcom-entity-picker-row")) {
  customElements.define("opcom-entity-picker-row", OpcomEntityPickerRow);
  console.info(
    "%c OPCOM-ENTITY-PICKER-ROW %c v1.3.0 ",
    "color:white;background:#2d7dbb;font-weight:bold;padding:2px 6px",
    "color:#2d7dbb;background:white;padding:2px 6px"
  );
}

window.customCards = window.customCards || [];
if (!window.customCards.find((c) => c.type === "opcom-entity-picker-row")) {
  window.customCards.push({
    type: "opcom-entity-picker-row",
    name: "OPCOM Entity Picker Row",
    description:
      "Entity picker row that writes the selected entity_id to an input_text helper (used by the OPCOM Inverter Setup card).",
  });
}
