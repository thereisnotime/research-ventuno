#!/usr/bin/env python3
"""Coding test: a fixed subset of HumanEval, in two variants, against a running OpenAI-compatible server.

hidden    The model gets the function signature and docstring and writes the function. It is then run against
          HumanEval's own unit tests, which the model never sees. Score: tasks whose hidden tests pass.
selftest  The model writes the function and its own assert-based tests. Three things are measured:
          - own pass:   its asserts pass on its own function (does it believe its code works?)
          - assert ok:  its asserts pass on the reference solution (are its tests actually correct?)
          - hidden:     the hidden tests pass on its function (does the code really work?)
          A task where own pass is true but hidden fails is a confident wrong answer.

Model code runs in a separate python3 -I process with a 10 s timeout and memory and process limits."""
import ast, json, os, re, resource, subprocess, sys, tempfile, time, urllib.request

CURRENT = None                         # (variant, task) being asked, for the caller's watchdog
HERE = os.path.dirname(os.path.abspath(__file__))
TASKS = [json.loads(l) for l in open(os.path.join(HERE, "HumanEval.jsonl"))][::4]      # 41 tasks, fixed

# Go, Rust and TypeScript: the same HumanEval tasks as translated by MultiPL-E (MultiPL-<lang>.jsonl, filtered to the
# same every-4th subset; MultiPL-E could not translate a few, so 38-39 per language). The board only collects the
# replies; they are compiled and graded afterwards off the board by grade_multi.py, which needs the toolchains
LANGS = {
    "go": {"name": "Go", "fence": "go",
           "tests": "a `func main()` with at least 5 checks of the form "
                    "`if got := {entry}(...); !reflect.DeepEqual(got, want) {{ panic(...) }}`"},
    "rs": {"name": "Rust", "fence": "rust",
           "tests": "a `fn main()` with at least 5 `assert_eq!` calls on `{entry}`"},
    "ts": {"name": "TypeScript", "fence": "typescript",
           "tests": "at least 5 top-level `assert.deepEqual({entry}(...), expected)` statements, after "
                    "`const assert = require('node:assert');`"},
}

HIDDEN_PROMPT_L = """Complete this {lang} function. Reply with the full function, including the signature and any imports,
in a single ```{fence} code block. Do not include tests, example usage or a main function.

```{fence}
{prompt}```"""

SELFTEST_PROMPT_L = """Implement this {lang} function, then test it.

```{fence}
{prompt}```

Reply with exactly two ```{fence} code blocks:
1. The full function, including the signature and any imports.
2. Your tests: {tests}, with concrete inputs and expected outputs, including edge cases. Work out each expected
   value from the specification, not by running the code."""


def lang_tasks(lang):
    rows = [json.loads(l) for l in open(os.path.join(HERE, f"MultiPL-{lang}.jsonl"))]
    for r in rows:
        r["entry_point"] = re.findall(r"(?:func|fn|function)\s+(\w+)\s*[(<]", r["prompt"])[-1]
    return rows

HIDDEN_PROMPT = """Complete this Python function. Reply with the full function, including the signature and any imports,
in a single ```python code block. Do not include tests or example usage.

```python
{prompt}```"""

SELFTEST_PROMPT = """Implement this Python function, then test it.

```python
{prompt}```

Reply with exactly two ```python code blocks:
1. The full function, including the signature and any imports.
2. Your tests: at least 5 `assert` statements that call `{entry}` with concrete inputs and expected outputs,
   including edge cases. Work out each expected value from the specification, not by running the code."""

# Runs each top-level statement of the test block on its own, so one wrong assert does not hide the others
HARNESS = r'''
import ast, json, sys
src, tests = open(sys.argv[1]).read(), open(sys.argv[2]).read()
g = {}
exec(compile(src, "solution", "exec"), g)
res = {"asserts": 0, "passed": 0, "errors": []}
nodes = []
for node in ast.parse(tests).body:
    if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test):
        nodes.extend(node.body)
    else:
        nodes.append(node)
for node in nodes:
    code = compile(ast.Module([node], []), "tests", "exec")
    if isinstance(node, ast.Assert):
        res["asserts"] += 1
        try:
            exec(code, g); res["passed"] += 1
        except Exception as e:
            res["errors"].append(f"{type(e).__name__}: {ast.unparse(node)[:120]}")
    else:
        try:
            exec(code, g)
        except Exception as e:
            res["errors"].append(f"setup {type(e).__name__}: {ast.unparse(node)[:120]}")
print(json.dumps(res))
'''


def limits():
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
    resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
    os.setsid()


def run_py(files, argv, timeout=10):
    with tempfile.TemporaryDirectory() as d:
        for name, text in files.items():
            open(os.path.join(d, name), "w").write(text)
        try:
            p = subprocess.run(["python3", "-I", *argv], cwd=d, capture_output=True, text=True, timeout=timeout,
                               preexec_fn=limits)
            return p.returncode, p.stdout, p.stderr[-300:]
        except subprocess.TimeoutExpired:
            return None, "", "timeout"


def hidden_pass(task, solution):
    prog = solution + "\n\n" + task["test"] + f"\n\ncheck({task['entry_point']})\n"
    rc, _, err = run_py({"t.py": prog}, ["t.py"])
    return rc == 0, err if rc != 0 else ""


def own_tests(solution, tests):
    rc, out, err = run_py({"h.py": HARNESS, "s.py": solution, "x.py": tests}, ["h.py", "s.py", "x.py"])
    try:
        return json.loads(out.strip().splitlines()[-1])
    except Exception:
        return {"asserts": 0, "passed": 0, "errors": [f"harness: {err or 'no output'}"]}


def blocks(text):
    return [b.strip() + "\n" for b in re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)]


def split_tests(code):
    """Models often put the asserts in the same block as the function: split at the first top-level test line."""
    lines = code.splitlines(keepends=True)
    for i, l in enumerate(lines):
        if re.match(r"(assert\b|if __name__|#\s*test|print\()", l, re.I):
            return "".join(lines[:i]), "".join(lines[i:])
    return code, ""


def chat(port, model, engine, prompt, max_tokens, thinking=False):
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
            "temperature": 0, "stream": True, "user": f"code-{time.time_ns()}"}
    if engine != "genie" and not thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    out, n = [], 0
    # Per socket read, not the whole reply. Glimmer 30B on the CPU reads prompts at ~1.2 t/s and sends nothing until
    # it is done, so a 400-token Go prompt sits silent for over 300 s (VENI 2026-12-25). Hangs are caught by the
    # phase watchdog in soak.py, which this must not undercut.
    with urllib.request.urlopen(req, timeout=1800) as r:
        for line in r:
            line = line.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            for c in json.loads(line[5:]).get("choices") or []:
                t = (c.get("delta") or {}).get("content")
                if t:
                    out.append(t); n += 1
    return "".join(out), n


def grade(t, variant, text):
    """Score one reply. Returns the result fields of a row."""
    text = text.split("</think>")[-1]          # reasoning that came back inside the content
    b = blocks(text)
    sol, tests = b[0] if b else text, ""
    if variant == "selftest":
        sol, tests = split_tests(sol)
        if len(b) > 1:
            tests = (tests + "\n" + "\n".join(b[1:])).strip() + "\n"
    if t["entry_point"] not in sol:            # model returned only the body: put the signature back
        sol = t["prompt"] + sol
    row = {}
    row["hidden"], row["hidden_err"] = hidden_pass(t, sol)
    if variant == "selftest":
        own = own_tests(sol, tests)
        ref = own_tests(t["prompt"] + t["canonical_solution"], tests)
        row.update(asserts=own["asserts"], own_passed=own["passed"],
                   own_pass=own["asserts"] > 0 and own["passed"] == own["asserts"],
                   ref_passed=ref["passed"],
                   asserts_correct=ref["asserts"] > 0 and ref["passed"] == ref["asserts"],
                   own_errors=own["errors"][:3], ref_errors=ref["errors"][:3])
    return row


def run_langs(port, model, engine, log, done, thinking, budget, langs, variants=None):
    """Go/Rust/TypeScript: collect replies only (graded later off the board). Same budgets as Python, plus 256
    tokens for the more verbose languages."""
    global CURRENT
    for lang in langs:
        L = LANGS[lang]
        for variant in variants or ("hidden", "selftest"):
            for t in lang_tasks(lang):
                if (lang, variant, t["task_id"]) in done:
                    continue
                p = (HIDDEN_PROMPT_L if variant == "hidden" else SELFTEST_PROMPT_L).format(
                    lang=L["name"], fence=L["fence"], prompt=t["prompt"], tests=L["tests"].format(entry=t["entry_point"]))
                CURRENT = (f"{lang}/{variant}", t["task_id"])
                s = time.time()
                b = budget or ((3072, 4096) if thinking else (1024, 1536))
                text, chunks = chat(port, model, engine, p, b[variant != "hidden"], thinking)
                log({"lang": lang, "variant": variant, "task": t["task_id"], "lat_s": round(time.time() - s, 1),
                     "chunks": chunks, "hidden": None, "reply": text[:8000]})


def run(port, model, engine, log, done=(), thinking=False, budget=None, langs=None, variants=None):
    """Log one row per (variant, task) via log(); tasks already in `done` are skipped (resume after a reset).
    `variants` limits a Go/Rust/TypeScript run to "hidden" or "selftest", so one model can be split across boards."""
    global CURRENT
    if langs:
        return run_langs(port, model, engine, log, done, thinking, budget, langs, variants)
    for variant in ("hidden", "selftest"):
        for t in TASKS:
            if (variant, t["task_id"]) in done:
                continue
            p = (HIDDEN_PROMPT if variant == "hidden" else SELFTEST_PROMPT).format(prompt=t["prompt"],
                                                                                 entry=t["entry_point"])
            CURRENT = (variant, t["task_id"])
            s = time.time()
            b = budget or ((3072, 4096) if thinking else (768, 1280))
            text, chunks = chat(port, model, engine, p, b[variant != "hidden"], thinking)
            row = {"variant": variant, "task": t["task_id"], "lat_s": round(time.time() - s, 1), "chunks": chunks,
                   **grade(t, variant, text), "reply": text[:6000]}
            log(row)


def regrade(path):
    """Regrade a results file in place from the stored replies (after a grader fix)."""
    tasks = {t["task_id"]: t for t in TASKS}
    rows = [json.loads(l) for l in open(path)]
    for r in rows:
        if "variant" in r and not r.get("wedge"):
            r.update(grade(tasks[r["task"]], r["variant"], r["reply"]))
    open(path, "w").write("".join(json.dumps(r) + "\n" for r in rows))


if __name__ == "__main__":
    # Standalone: code_bench.py <port> <model> <engine> <out.jsonl>, or code_bench.py --regrade <file.jsonl>...
    if sys.argv[1] == "--regrade":
        for f in sys.argv[2:]:
            regrade(f)
        raise SystemExit(0)
    port, model, engine, out = sys.argv[1:5]
    run(int(port), model, engine, lambda r: print(json.dumps(r), file=open(out, "a")))
