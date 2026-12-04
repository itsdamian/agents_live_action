import { argvText, parseArgv, quoteArg, tokenize } from "./argv";

describe("tokenize", () => {
  it("splits on any whitespace and ignores the edges", () => {
    expect(tokenize("  go   test\t./... \n").argv).toEqual(["go", "test", "./..."]);
    expect(tokenize("   ")).toEqual({ argv: [], error: null });
    expect(tokenize("")).toEqual({ argv: [], error: null });
  });

  it("double quotes keep spaces; \\\" and \\\\ are escapes inside them, other backslashes stay", () => {
    expect(tokenize('go test -run "Test One"').argv).toEqual(["go", "test", "-run", "Test One"]);
    expect(tokenize('echo "say \\"hi\\" \\\\ \\n"').argv).toEqual(["echo", 'say "hi" \\ \\n']);
  });

  it("single quotes are literal, even a backslash or a double quote", () => {
    expect(tokenize("echo 'a \\ \"b\" c'").argv).toEqual(["echo", 'a \\ "b" c']);
  });

  it("a backslash outside quotes makes the next character literal", () => {
    expect(tokenize("cat my\\ file.txt").argv).toEqual(["cat", "my file.txt"]);
    expect(tokenize("echo \\'x\\'").argv).toEqual(["echo", "'x'"]);
  });

  it("neighbouring pieces join into one argument", () => {
    expect(tokenize('a"b c"d').argv).toEqual(["ab cd"]);
    expect(tokenize("--name='Jane Doe'").argv).toEqual(["--name=Jane Doe"]);
  });

  it("expands nothing: $VAR, globs, ~, pipes and backticks are plain characters", () => {
    expect(tokenize("sh -c $HOME/*.go ~/x | wc `id`").argv).toEqual(["sh", "-c", "$HOME/*.go", "~/x", "|", "wc", "`id`"]);
  });

  it("names the problem for an unreadable line", () => {
    expect(tokenize('go test "unclosed').error).toContain("引號（\"）沒有結束");
    expect(tokenize("go test 'unclosed").error).toContain("引號（'）沒有結束");
    expect(tokenize("go test \\").error).toContain("反斜線");
    expect(tokenize('go "" build').error).toContain("空字串");
    expect(tokenize("go ''").error).toContain("空字串");
  });

  it("parseArgv gives what was read, without the error", () => {
    expect(parseArgv('a "b c"')).toEqual(["a", "b c"]);
    expect(parseArgv('a "unclosed')).toEqual(["a"]);
  });
});

describe("argvText / quoteArg", () => {
  it("plain arguments are left alone, so the template commands read as they always did", () => {
    expect(argvText(["go", "build", "./..."])).toBe("go build ./...");
    expect(argvText(["mvn", "-o", "-q", "-B", "test"])).toBe("mvn -o -q -B test");
    expect(argvText(["go", "-C", "core", "test", "-run=TestA,TestB", "./..."])).toBe("go -C core test -run=TestA,TestB ./...");
  });

  it("quotes what needs it", () => {
    expect(quoteArg("Test One")).toBe('"Test One"');
    expect(quoteArg('say "hi"')).toBe('"say \\"hi\\""');
    expect(quoteArg("a\\b")).toBe('"a\\\\b"');
    expect(quoteArg("$HOME")).toBe('"$HOME"');
    expect(quoteArg("")).toBe('""');
  });

  it("what argvText writes, tokenize reads back (every awkward argument)", () => {
    const awkward = ["go", "a b", "  lead and trail  ", 'q"uote', "it's", "back\\slash", "tab\there", "new\nline", "$HOME/*", "ünï-中文", "x=y z", "--flag=\"v\""];
    for (const arg of awkward) expect(tokenize(argvText(["cmd", arg, "end"])).argv).toEqual(["cmd", arg, "end"]);
    expect(tokenize(argvText(awkward)).argv).toEqual(awkward);
  });
});
