import { checkProjectId, checkSubPath, joinLocalPath, parseGithubUrl, suggestProjectId } from "./importRules";

describe("importRules: same answers as backend/tests/test_importer.py", () => {
  it.each([
    ["https://github.com/octocat/Hello-World", "", "octocat", "Hello-World", null],
    ["https://github.com/octocat/Hello-World/", "", "octocat", "Hello-World", null],
    ["https://github.com/octocat/Hello-World.git", "", "octocat", "Hello-World", null],
    ["https://github.com/o/r", "v1.2", "o", "r", "v1.2"],
    ["https://github.com/o/r/tree/main/", "", "o", "r", "main"],
    ["https://github.com/o/r/tree/feat/x-1", "", "o", "r", "feat/x-1"],
    ["https://github.com/o/r/tree/main", "main", "o", "r", "main"],
    ["https://github.com/o/.github", "", "o", ".github", null],
  ])("accepts %s (%s)", (url, ref, owner, repo, used) => {
    expect(parseGithubUrl(url, ref)).toEqual({ owner, repo, ref: used });
  });

  it.each([
    ["http://github.com/o/r", ""], ["https://user:pw@github.com/o/r", ""], ["https://github.com:443/o/r", ""],
    ["https://github.com/o/r?x=1", ""], ["https://github.com/o/r#x", ""], ["https://github.com/o/r/tree/main?x=1", ""],
    ["https://gitlab.com/o/r", ""], ["https://github.com.evil.test/o/r", ""], ["https://github.com/o", ""],
    ["https://github.com/o/r/issues", ""], ["https://github.com/o/..", ""], ["https://github.com/o/.git", ""],
    ["https://github.com/-o/r", ""], [`https://github.com/${"o".repeat(40)}/r`, ""], ["https://github.com/o/r\n", ""],
    ["https://github.com/o/r%2f..", ""], [" https://github.com/o/r", ""], ["git@github.com:o/r.git", ""],
    ["https://github.com/o/r/tree/a/../b", ""], ["https://github.com/o/r/tree/a//b", ""], ["https://github.com/o/r", "/main"],
    ["https://github.com/o/r", "main/"], ["https://github.com/o/r", "a/./b"], ["https://github.com/o/r", "a b"],
    ["https://github.com/o/r", "a%2e%2e"], ["https://github.com/o/r", "main\n"], ["https://github.com/o/r/tree/main", "dev"],
  ])("refuses %j (%j)", (url, ref) => {
    expect(parseGithubUrl(url, ref)).toHaveProperty("error");
  });

  it("checks project ids", () => {
    for (const ok of ["shop", "0-a", "a".repeat(50)]) expect(checkProjectId(ok)).toBeNull();
    for (const bad of ["", "Shop", "../x", ".x", "-x", "x\n", "logs", "a".repeat(51), "商店"]) expect(checkProjectId(bad)).not.toBeNull();
  });

  it("joins and checks the path inside a folder", () => {
    expect(joinLocalPath("team", " app/ ")).toBe("team/app");
    expect(joinLocalPath("team", "  ")).toBe("team");
    for (const ok of ["", "app", "a/b/"]) expect(checkSubPath(ok)).toBeNull();
    for (const bad of ["/etc", "..", "a/../b", "./a"]) expect(checkSubPath(bad)).not.toBeNull();
  });

  it("suggests an id that passes its own check", () => {
    expect(suggestProjectId("Hello-World")).toBe("hello-world");
    expect(suggestProjectId(".My App_2.0-")).toBe("my-app-2-0");
    expect(suggestProjectId("商店")).toBe("");
    expect(checkProjectId(suggestProjectId("x".repeat(49) + "--y"))).toBeNull();
  });
});
