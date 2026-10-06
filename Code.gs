// =============================================================================
// OPCOM Telemetry Collector - Google Apps Script  (v3 - reduced fields)
// =============================================================================
// Receives POSTs from Home Assistant installations running the OPCOM
// Battery Optimizer. One row per install (keyed by payload.instance_id).
// Three columns per month (YYYY-MM): revenue lei, export kWh, import kWh.
//
// Column layout (v3):
//   A: instance_id
//   B: public_ip
//   C: hostname
//   D: country
//   E: city
//   F: ha_version
//   G: inverter_model
//   H: inverter_serial
//   I: updated_on          (overwritten every POST; replaces first_seen+last_seen)
//   J..: monthly data, 3 columns per month ("<YYYY-MM> lei", "kWhOut", "kWhIn")
//
// Fields removed from v2: supervisor_version, inverter_firmware, install_type,
// timezone, first_seen, last_seen.
//
// DEPLOYMENT STEPS:
//   1. Open your Google Sheet
//   2. Extensions -> Apps Script
//   3. Replace Code.gs content with this file's content, Save (Ctrl+S)
//   4. Deploy -> Manage deployments -> pencil icon -> Version: "New version"
//      -> Deploy. (URL stays the same.)
//   5. Test by running test_doPost from the function dropdown.
// =============================================================================

const COL_INSTANCE_ID = 1;
const COL_IP          = 2;
const COL_HOSTNAME    = 3;
const COL_COUNTRY     = 4;
const COL_CITY        = 5;
const COL_HA_VER      = 6;
const COL_INV_MODEL   = 7;
const COL_INV_SERIAL  = 8;
const COL_UPDATED_ON  = 9;
const FIRST_MONTH_COL = 10;  // monthly columns start here (3 per month)

const HEADER_ROW = [
  'instance_id', 'public_ip', 'hostname', 'country', 'city',
  'ha_version', 'inverter_model', 'inverter_serial', 'updated_on'
];

const MONTH_SUFFIXES = [' lei', ' kWhOut', ' kWhIn'];


function doPost(e) {
  try {
    const payload = JSON.parse(e.postData.contents);
    const sheet = SpreadsheetApp.getActiveSpreadsheet().getActiveSheet();

    if (sheet.getLastRow() === 0) {
      sheet.getRange(1, 1, 1, HEADER_ROW.length).setValues([HEADER_ROW]);
      sheet.setFrozenRows(1);
    }

    const instanceId = String(payload.instance_id || '').trim();
    if (!instanceId) {
      return _resp({ok: false, error: 'missing instance_id'});
    }

    // Find or create install row
    const lastRow = sheet.getLastRow();
    let rowIndex = -1;
    if (lastRow >= 2) {
      const ids = sheet.getRange(2, COL_INSTANCE_ID, lastRow - 1, 1).getValues();
      for (let i = 0; i < ids.length; i++) {
        if (String(ids[i][0]).trim() === instanceId) {
          rowIndex = i + 2;
          break;
        }
      }
    }
    if (rowIndex === -1) {
      rowIndex = lastRow + 1;
    }

    // updated_on: use payload if provided, else now()
    const updatedOn = payload.updated_on ||
      Utilities.formatDate(new Date(), 'UTC', "yyyy-MM-dd'T'HH:mm:ss'Z'");

    // Write identity + updated_on
    sheet.getRange(rowIndex, COL_INSTANCE_ID).setValue(instanceId);
    sheet.getRange(rowIndex, COL_IP).setValue(payload.public_ip || '');
    sheet.getRange(rowIndex, COL_HOSTNAME).setValue(payload.hostname || '');
    sheet.getRange(rowIndex, COL_COUNTRY).setValue(payload.country || '');
    sheet.getRange(rowIndex, COL_CITY).setValue(payload.city || '');
    sheet.getRange(rowIndex, COL_HA_VER).setValue(payload.ha_version || '');
    sheet.getRange(rowIndex, COL_INV_MODEL).setValue(payload.inverter_model || '');
    sheet.getRange(rowIndex, COL_INV_SERIAL).setValue(payload.inverter_serial || '');
    sheet.getRange(rowIndex, COL_UPDATED_ON).setValue(updatedOn);

    // Find or create the three month columns and write values
    const month = String(payload.month || '').trim();
    if (month) {
      const headersWanted = MONTH_SUFFIXES.map(s => month + s);
      const values = [
        _parseNum(payload.month_revenue_lei),
        _parseNum(payload.month_export_kwh),
        _parseNum(payload.month_import_kwh),
      ];
      for (let i = 0; i < headersWanted.length; i++) {
        const col = _findOrCreateMonthColumn(sheet, headersWanted[i]);
        sheet.getRange(rowIndex, col).setValue(values[i]);
      }
    }

    return _resp({ok: true, row: rowIndex, month: month});

  } catch (err) {
    return _resp({ok: false, error: String(err).slice(0, 200)});
  }
}


// -----------------------------------------------------------------------------
// Find a column whose header matches `want`. If missing, create one at the end.
// Writes the header as a PLAIN STRING (prefixed with "'") so Sheets can't
// auto-convert e.g. "2026-10 lei" into a Date object.
// -----------------------------------------------------------------------------
function _findOrCreateMonthColumn(sheet, want) {
  const lastCol = sheet.getLastColumn();
  if (lastCol >= FIRST_MONTH_COL) {
    const headers = sheet.getRange(1, FIRST_MONTH_COL, 1, lastCol - FIRST_MONTH_COL + 1).getValues()[0];
    for (let i = 0; i < headers.length; i++) {
      if (String(headers[i]).trim() === want) {
        return FIRST_MONTH_COL + i;
      }
    }
  }
  const newCol = Math.max(lastCol, FIRST_MONTH_COL - 1) + 1;
  sheet.getRange(1, newCol).setValue("'" + want);
  return newCol;
}


function _parseNum(v) {
  if (v === null || v === undefined || v === '') return '';
  const n = parseFloat(v);
  return isNaN(n) ? v : n;
}


function _resp(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}


// Test from Apps Script editor: select test_doPost in function dropdown, click Run.
// Writes one test row to the sheet. Check the Execution log + the sheet.
function test_doPost() {
  const fakeEvent = {
    postData: {
      contents: JSON.stringify({
        instance_id: 'test-uuid-0000',
        public_ip: '1.2.3.4',
        hostname: 'test-ha',
        country: 'RO',
        city: 'Bucharest',
        ha_version: '2026.9.3',
        inverter_model: 'Solis S6 EH3P',
        inverter_serial: '12345-ABCDE',
        month: Utilities.formatDate(new Date(), 'UTC', 'yyyy-MM'),
        month_revenue_lei: 234.56,
        month_export_kwh: 450.0,
        month_import_kwh: 120.5,
        updated_on: new Date().toISOString()
      })
    }
  };
  const result = doPost(fakeEvent);
  Logger.log(result.getContent());
}
