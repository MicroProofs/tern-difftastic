// `bun test test/words.test.ts`: the changes bin/dft emits mark only the changed words, for every
// way difftastic diffs a file: by syntax (comments and strings are word-diffed), by lines (text,
// and files past its byte, graph or parse-error limits). Each case is a git change run through
// `dft --emit`; a changed line is listed as `-3 brown` (old line 3, its marked text, `|` between
// marks), and a changed line with nothing marked as `-3`.

import { beforeAll, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import * as path from "node:path";

const DFT = path.join(import.meta.dir, "..", "bin", "dft");
const repo = mkdtempSync(path.join(tmpdir(), "dft-words-"));

// [file, old text, new text]
const files: [string, string, string][] = [
	["a.md", "# Title\n\nThe quick brown fox jumps over the lazy dog.\n\n- item one\n", "# Title\n\nThe quick red fox jumps over the lazy dog.\n\n- item two\n"],
	["a.txt", "alpha beta gamma\nkept\n", "alpha BETA gamma\nkept\n"],
	["reflow.txt", "one two three\nfour five\n", "one two\nthree four five six\n"],
	["blank.txt", "a\nb c\n", "a\n\nb  c\n"],
	["a.luau", "-- say hello to the whole world\nlocal greeting = \"hello brave new world\"\nlocal count = total + 1\n", "-- say hello to the entire world\nlocal greeting = \"hello bold new world\"\nlocal count = total + 2\n"],
	["a.ak", "// say hello to the whole world\npub fn greeting() {\n  \"hello brave new world\"\n}\n", "// say hello to the entire world\npub fn greeting() {\n  \"hello bold new world\"\n}\n"],
	["a.ts", "// say hello to the whole world\nconst greeting = \"hello brave new world\";\nconst count = total + 1;\n", "// say hello to the entire world\nconst greeting = \"hello bold new world\";\nconst count = total + 2;\n"],
	["a.rs", "// say hello to the whole world\nfn main() {\n    let greeting = \"hello brave new world\";\n    let count = total + 1;\n}\n", "// say hello to the entire world\nfn main() {\n    let greeting = \"hello bold new world\";\n    let count = total + 2;\n}\n"],
	["a.py", "# say hello to the whole world\ngreeting = \"hello brave new world\"\ncount = total + 1\n", "# say hello to the entire world\ngreeting = \"hello bold new world\"\ncount = total + 2\n"],
	["doc.py", "def f():\n    \"\"\"Say hello to the\n    whole wide world.\"\"\"\n    return \"hello world\"\n", "def f():\n    \"\"\"Say hello to the\n    entire wide world.\"\"\"\n    return \"hello big world\"\n"],
	["a.go", "package main\n\n// say hello to the whole world\nvar greeting = \"hello brave new world\"\nvar count = total + 1\n", "package main\n\n// say hello to the entire world\nvar greeting = \"hello bold new world\"\nvar count = total + 2\n"],
	["a.json", "{\n  \"greeting\": \"hello brave new world\",\n  \"count\": 1\n}\n", "{\n  \"greeting\": \"hello bold new world\",\n  \"count\": 2\n}\n"],
	["a.yaml", "# say hello to the whole world\ngreeting: hello brave new world\nquoted: \"hello brave new world\"\ncount: 1\n", "# say hello to the entire world\ngreeting: hello bold new world\nquoted: \"hello bold new world\"\ncount: 2\n"],
	["a.toml", "# say hello to the whole world\ngreeting = \"hello brave new world\"\ncount = 1\n", "# say hello to the entire world\ngreeting = \"hello bold new world\"\ncount = 2\n"],
	["a.html", "<p>hello brave new world</p>\n", "<p>hello bold new world</p>\n"],
	["space.ts", "// keep a b\nconst s = \"keep a b\";\n", "// keep a  b\nconst s = \"keep a  b\";\n"],
	["space.py", "# keep a b\ns = \"keep a b\"\n", "# keep a  b\ns = \"keep a  b\"\n"],
	["root.yaml", "hello brave\n", "hello bold\n"],
	["a.tsx", "const a = <p>hello brave new world</p>;\nconst b = \"one two\";\n", "const a = <p>hello bold new world</p>;\nconst b = \"three four\";\n"],
];
// Past a limit difftastic diffs by lines: these get a limit of their own (see `limited`).
const fill = Array.from({ length: 40 }, (_, i) => `fn f${i}() { let x${i} = ${i}; }\n`).join("");
const big = (w: string) => `${fill}// say hello to the ${w} world\nfn g() { let s = "hello ${w} new world"; }\n`;
const broken = (w: string) => `fn g( { let s = "hello ${w} new world"; ]]\n// say hello to the ${w} world\n`;
// 501 adjacent lines with one word changed each: 1,002 word edits, past what dft diffs as one text.
const tails = (w: string) => Array.from({ length: 501 }, () => `keep ${w} tail\n`).join("");
files.push(["bytes.rs", big("brave"), big("bold")], ["graph.rs", big("brave"), big("bold")], ["broken.rs", broken("brave"), broken("bold")], ["long.txt", tails("old"), tails("new")]);

const git = (...args: string[]) => {
	const r = spawnSync("git", args, { cwd: repo, encoding: "utf8" });
	if (r.status !== 0) throw new Error(`git ${args.join(" ")}: ${r.stderr}`);
};

beforeAll(() => {
	git("init", "-q");
	for (const [name, old] of files) writeFileSync(path.join(repo, name), old);
	git("add", ".");
	git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "old");
	for (const [name, , neu] of files) writeFileSync(path.join(repo, name), neu);
});

// Changed lines of `file` as `dft --emit` records them.
function marks(file: string, env: Record<string, string> = {}): string[] {
	const dir = mkdtempSync(path.join(tmpdir(), "dft-words-emit-"));
	const r = spawnSync("bun", [DFT, "--emit", dir, "HEAD", "--", file], { cwd: repo, encoding: "utf8", env: { ...process.env, DFT_VCS: "git", ...env } });
	expect(r.status).toBe(0);
	const [name] = readdirSync(path.join(dir, "records")).filter((n) => n.endsWith(".json"));
	const rec = JSON.parse(readFileSync(path.join(dir, "records", name), "utf8"));
	const texts = [readFileSync(path.join(dir, "old", file)), readFileSync(path.join(dir, "new", file))];
	const out: { key: [number, number]; text: string }[] = [];
	for (const chunk of rec.difft.chunks) {
		for (const row of chunk) {
			for (const [side, s] of [row.lhs, row.rhs].entries()) {
				if (!s?.changes.length) continue;
				const line = texts[side].toString().split("\n")[s.line_number];
				const bytes = Buffer.from(line);
				const marked = s.changes
					.filter((c: { start: number; end: number }) => c.end > c.start)
					.sort((a: { start: number }, b: { start: number }) => a.start - b.start)
					.map((c: { start: number; end: number }) => bytes.subarray(c.start, c.end).toString());
				out.push({ key: [side, s.line_number], text: `${side ? "+" : "-"}${s.line_number + 1}${marked.length ? ` ${marked.join("|")}` : ""}` });
			}
		}
	}
	return out.sort((a, b) => a.key[1] - b.key[1] || a.key[0] - b.key[0]).map((o) => o.text);
}

const limited: Record<string, Record<string, string>> = {
	"bytes.rs": { DFT_BYTE_LIMIT: "100" },
	"graph.rs": { DFT_GRAPH_LIMIT: "10", DFT_RETRY_GRAPH_LIMIT: "10" },
	"broken.rs": { DFT_PARSE_ERROR_LIMIT: "0" },
};

const comment = ["-1 whole", "+1 entire"];
const string = (n: number) => [`-${n} brave`, `+${n} bold`];
const count = (n: number) => [`-${n} 1`, `+${n} 2`];

const expected: Record<string, string[]> = {
	// Text: Markdown, plain text, and languages difftastic has no parser for (Luau, Aiken).
	"a.md": ["-3 brown", "+3 red", "-5 one", "+5 two"],
	"a.txt": ["-1 beta", "+1 BETA"],
	// A rewrapped paragraph is diffed as one text, as difftastic's own output marks it: " three"
	// left line 1, "three " and " six" on new line 2, and lines with nothing marked stay changed.
	"reflow.txt": ["-1  three", "+1", "-2", "+2 three | six"],
	// The added blank line stays changed; the second space is the change.
	"blank.txt": ["-2", "+2", "+3  "],
	"a.luau": [...comment, ...string(2), ...count(3)],
	"a.ak": [...comment, "-3 brave", "+3 bold"],
	// Syntax: a comment and a string word-diffed by difftastic, a number changed.
	"a.ts": [...comment, ...string(2), ...count(3)],
	"a.rs": [...comment, ...string(3), ...count(4)],
	"a.py": [...comment, ...string(2), ...count(3)],
	// A docstring over two lines (the first, unchanged, is still part of a changed string), and a
	// word inserted with its space, so the old string has no word of its own.
	"doc.py": ["-2", "+2", "-3 whole", "+3 entire", "-4", "+4 big "],
	"a.go": ["-3 whole", "+3 entire", ...string(4), ...count(5)],
	"a.json": [...string(2), ...count(3)],
	"a.yaml": [...comment, ...string(2), ...string(3), ...count(4)],
	"a.toml": [...comment, ...string(2), ...count(3)],
	"a.html": ["-1 brave", "+1 bold"],
	// A space added inside a comment and a string: the added space is marked (`+1` then " ").
	"space.ts": ["-1", "+1  ", "-2", "+2  "],
	"space.py": ["-1", "+1  ", "-2", "+2  "],
	// Atoms difftastic left whole (too few words in common by its measure): still word-diffed.
	"root.yaml": ["-1 brave", "+1 bold"],
	"a.tsx": ["-1 brave", "+1 bold", "-2 one|two", "+2 three|four"],
	// Past difftastic's limits: diffed by lines.
	"bytes.rs": ["-41 brave", "+41 bold", "-42 brave", "+42 bold"],
	"graph.rs": ["-41 brave", "+41 bold", "-42 brave", "+42 bold"],
	"broken.rs": ["-1 brave", "+1 bold", "-2 brave", "+2 bold"],
	// Too many edits for one diff of the block: each aligned row is diffed on its own.
	"long.txt": Array.from({ length: 501 }, (_, i) => [`-${i + 1} old`, `+${i + 1} new`]).flat(),
};

for (const [file, want] of Object.entries(expected)) {
	test(file, () => {
		expect(marks(file, limited[file])).toEqual(want);
	});
}
