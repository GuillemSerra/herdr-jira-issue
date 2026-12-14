const KEY = /^[A-Z][A-Z0-9_]*-[0-9]+$/;
const KEY_IN_TEXT = /\b([A-Za-z][A-Za-z0-9_]*-[0-9]+)(?![A-Za-z0-9])/;
const URL_PARTS = /^(https:\/\/[^/?#]+)([^?#]*)(\?[^#]*)?/i;

export function normalizeKey(text) {
  const key = String(text ?? "").trim().toUpperCase();
  return KEY.test(key) ? key : null;
}

export function siteOrigin(site) {
  return String(site ?? "").trim().replace(/\/+$/, "").toLowerCase();
}

function decoded(text) {
  try {
    return decodeURIComponent(text);
  } catch {
    return null;
  }
}

export function keyFromUrl(url, site) {
  const parts = URL_PARTS.exec(String(url ?? ""));
  if (!parts || parts[1].toLowerCase() !== siteOrigin(site)) return null;
  const browse = /\/browse\/([^/?#]+)/.exec(parts[2]);
  if (browse) return normalizeKey(decoded(browse[1]));
  const selected = /[?&]selectedIssue=([^&]+)/.exec(parts[3] ?? "");
  return selected ? normalizeKey(decoded(selected[1])) : null;
}

export function keyFromBranch(branch) {
  const found = KEY_IN_TEXT.exec(String(branch ?? ""));
  return found ? normalizeKey(found[1]) : null;
}
