// What may be imported (plan §8). The same rules as backend/core/importer.py and import_service.py,
// so most mistakes are explained while typing; the server checks again and has the last word.
// Each check returns the message to show, or null when the value is fine.

const PROJECT_ID = /^[a-z0-9][a-z0-9-]{0,49}$/;
const GITHUB_URL = /^https:\/\/github\.com\/([A-Za-z0-9][A-Za-z0-9-]{0,38})\/([A-Za-z0-9._-]{1,100})(?:\/tree\/([^?#]+?))?\/?$/;
const REF = /^[A-Za-z0-9._/+@-]{1,200}$/;
const RESERVED_IDS = new Set(["logs"]);

export function checkProjectId(id: string): string | null {
  return PROJECT_ID.test(id) && !RESERVED_IDS.has(id) ? null : "專案 id 只能用小寫英文、數字和 -，開頭不能是 -，最多 50 個字。";
}

const validRef = (ref: string) => REF.test(ref) && !ref.includes("..") && ref.split("/").every((p) => p !== "" && p !== ".");

export interface GithubSource {
  owner: string;
  repo: string;
  ref: string | null;
}

export function parseGithubUrl(url: string, ref = ""): GithubSource | { error: string } {
  const m = GITHUB_URL.exec(url);
  if (!m) return { error: "只接受 https://github.com/<擁有者>/<repo> 這種公開網址。" };
  const repo = m[2]!.replace(/\.git$/, "");
  if (repo === "" || repo === "." || repo === "..") return { error: "網址裡的 repo 名稱不合格。" };
  const inUrl = m[3] ?? "";
  if (inUrl && ref && inUrl !== ref) return { error: "網址裡的分支和另外填的分支不同，請只留一個。" };
  const used = ref || inUrl;
  if (used && !validRef(used)) return { error: "分支名稱不合格。" };
  return { owner: m[1]!, repo, ref: used || null };
}

/** The folder below the import root: the chosen one plus an optional path inside it. */
export function joinLocalPath(dir: string, sub: string): string {
  const rest = sub.trim().replace(/\/+$/, "");
  return rest ? `${dir}/${rest}` : dir;
}

export function checkSubPath(sub: string): string | null {
  const value = sub.trim();
  if (value === "") return null;
  if (value.startsWith("/")) return "只能用相對路徑，開頭不能是 /。";
  return value.split("/").some((p) => p === "." || p === "..") ? "路徑不能含有 . 或 ..。" : null;
}

/** A project id made from a folder or repo name ("" when nothing usable is left). */
export function suggestProjectId(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+/, "").slice(0, 50).replace(/-+$/, "");
}
