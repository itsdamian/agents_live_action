// A command as one editable line, and back (the 執行環境 command editor).
//
// The sandbox runs an argv, never a shell, so quotes mean nothing to it: they only let one argument
// contain spaces. The grammar is the small part of POSIX shell word splitting that is needed for that,
// with no expansion of any kind ($VAR, globs, ~ and `...` stay literal characters):
//
//   - whitespace outside quotes separates arguments
//   - 'single quotes' keep everything inside literally
//   - "double quotes" keep everything inside, except that \" and \\ stand for " and \
//   - outside quotes a backslash makes the next character literal (so "\ " is a space in the argument)
//   - pieces next to each other join: a"b c"d is the one argument "ab cd"

export interface ParsedArgv {
  argv: string[];
  /** Why the line cannot be an argv (Traditional Chinese), or null. */
  error: string | null;
}

export function tokenize(text: string): ParsedArgv {
  const argv: string[] = [];
  let cur = "";
  let inToken = false;
  let quote: "'" | '"' | null = null;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]!;
    if (quote === "'") {
      if (ch === "'") quote = null;
      else cur += ch;
    } else if (quote === '"') {
      if (ch === '"') quote = null;
      else if (ch === "\\" && (text[i + 1] === '"' || text[i + 1] === "\\")) cur += text[++i]!;
      else cur += ch;
    } else if (/\s/.test(ch)) {
      if (inToken) {
        argv.push(cur);
        cur = "";
        inToken = false;
      }
    } else if (ch === "'" || ch === '"') {
      quote = ch;
      inToken = true;
    } else if (ch === "\\") {
      if (i + 1 >= text.length) return { argv, error: "結尾的反斜線（\\）後面沒有字元。" };
      cur += text[++i]!;
      inToken = true;
    } else {
      cur += ch;
      inToken = true;
    }
  }
  if (quote !== null) return { argv, error: `引號（${quote}）沒有結束。` };
  if (inToken) argv.push(cur);
  if (argv.some((a) => a === "")) return { argv, error: "參數不能是空字串（\"\"）。" };
  return { argv, error: null };
}

/** The arguments of a line; an unreadable line gives what was read before the problem. */
export const parseArgv = (text: string): string[] => tokenize(text).argv;

const PLAIN = /^[A-Za-z0-9_@%+=:,./-]+$/;

/** One argument as it has to be written on the line so that `tokenize` gives it back. */
export function quoteArg(arg: string): string {
  if (PLAIN.test(arg)) return arg;
  return `"${arg.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

export const argvText = (argv: string[]): string => argv.map(quoteArg).join(" ");
