// HTML with mandatory escaping: every interpolated value is escaped unless
// it is a trusted fragment made by html`` itself (or raw(), for fixed markup).

const TRUSTED = Symbol("trusted-html");

export function escape(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function trusted(text) {
  return { [TRUSTED]: true, text, toString: () => text };
}

export function raw(text) {
  return trusted(String(text));
}

function part(value) {
  if (value && value[TRUSTED]) return value.text;
  if (Array.isArray(value)) return value.map(part).join("");
  if (value === false || value === null || value === undefined) return "";
  return escape(value);
}

export function html(strings, ...values) {
  let out = strings[0];
  values.forEach((value, i) => {
    out += part(value) + strings[i + 1];
  });
  return trusted(out);
}

export function text(fragment) {
  return fragment && fragment[TRUSTED] ? fragment.text : escape(fragment);
}
