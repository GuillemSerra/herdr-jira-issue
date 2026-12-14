import { appHome, readTextFile, run } from "herdr";
import { keyFromUrl } from "./jira-key.js";

export function modFolder() {
  return `${appHome()}/mods/jira-issue`;
}

export async function readSettings() {
  try {
    const text = await readTextFile(`${modFolder()}/settings.json`);
    return text ? JSON.parse(text) : null;
  } catch {
    return null;
  }
}

export function openIssue(key, pane) {
  const args = { direction: "right", argv: ["python3", `${modFolder()}/viewer/jira-view`, key] };
  if (pane) args.pane = pane;
  run("pane.split", args);
}

export async function handleLink({ link, source }) {
  if (link.kind !== "url") return "pass";
  const settings = await readSettings();
  const key = settings ? keyFromUrl(link.url, settings.site) : null;
  if (!key) return "pass";
  openIssue(key, source.pane);
  return "handled";
}
