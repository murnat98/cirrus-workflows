# Cirrus

Cirrus is a small programming language for [Google Cloud Workflows](https://cloud.google.com/workflows).
You write workflows like ordinary code, and `cirrus build` compiles them into the YAML that Workflows deploys.

<table>
<tr><th>Cirrus (13 lines)</th><th>Generated Workflows YAML (29 lines)</th></tr>
<tr><td>

```js
workflow main(args) {
    total = 0
    for order in args.orders {
        if order.status == "cancelled" {
            continue
        }
        total += order.amount
    }
    try {
        resp = http.post(args.url, body: {total: total})
    } retry http.default_retry
    return resp.body
}
```

</td><td>

```yaml
main:
  params: [args]
  steps:
    - assign_2:
        assign:
          - total: 0
    - for_3:
        for:
          value: order
          in: ${args.orders}
          steps:
            - if_4:
                switch:
                  - condition: ${order.status == "cancelled"}
                    next: continue
            - assign_7:
                assign:
                  - total: ${total + order.amount}
    - try_9:
        try:
          call: http.post
          args:
            url: ${args.url}
            body:
              total: ${total}
          result: resp
        retry: ${http.default_retry}
    - return_12:
        return: ${resp.body}
```

</td></tr>
</table>

The language is deliberately small. Every construct maps directly to a Workflows feature, so anything you can
write in Workflows YAML you can write in Cirrus, and the generated YAML stays readable.

## Quick start

Cirrus needs Python 3.8+ and has no dependencies.

```bash
pip install -e .
```

```bash
cirrus build workflow.cirrus -o workflow.yaml
```

```bash
gcloud workflows deploy my-workflow --source=workflow.yaml --location=us-central1
```

Without installing, run `python -m cirrus` instead of `cirrus`. Other commands:

| Command | What it does |
|---|---|
| `cirrus build FILE` | print YAML to stdout (`-o OUT` writes a file, `--json` emits JSON, `--no-header` drops the comment) |
| `cirrus check FILE` | report errors and warnings without writing output (`--strict` fails on warnings) |
| `cirrus build -` | read the program from stdin |

Errors point at the exact source location:

```
error: unknown step 'chek_quota'
  --> deploy.cirrus:5:9
   |
 5 |         goto chek_quota
   |         ^
  = hint: did you mean 'check_quota'?
```

See [`examples/`](examples) for complete programs next to their compiled YAML. [`examples/tour.cirrus`](examples/tour.cirrus)
uses every feature in one file.

**Documentation:** this README is a guide. [`docs/reference.md`](docs/reference.md) is the complete language
reference: every rule, how each construct compiles, all diagnostics, the CLI and the Python API.

**Editor support:** [`editors/vim`](editors/vim) adds highlighting, indentation and `:make` to Neovim and Vim.

---

## Language guide

### Program structure

A file contains workflows. `main` is the entry point and receives the execution argument. Any other workflow is
a *subworkflow* you can call like a function.

```js
workflow main(args) {
    return greet(args.name)
}

workflow greet(name, greeting = "Hello") {   // parameters can have constant defaults
    return greeting + ", " + name
}
```

For small scripts you can skip `workflow main`: statements at the top level of the file become `main`, and the
execution argument is available as `args`.

To reuse code without making a subworkflow, write a *function* with `fn`. The compiler copies it into every call
(see [Functions](#functions)).

Statements end at the end of a line. Use `;` to put several on one line. A line continues if it ends with an
operator, or if a `(`, `[` or `{` is still open. Comments are `// ...`, `# ...` and `/* ... */`.

### Values

| Cirrus | Notes |
|---|---|
| `42`, `-7`, `3.14`, `1e-3` | integers and doubles |
| `"text"`, `'text'` | escapes: `\n \t \r \\ \" \' \uXXXX` |
| `"""multi-line"""` | common indentation and the opening and closing lines are stripped |
| `` `Hello ${name}!` `` | template string: compiles to `"Hello " + name + "!"` |
| `true`, `false`, `null` | |
| `[1, "two", x]` | list |
| `{name: "Ada", "e-mail": e, [key]: v}` | map. Keys are names, strings or integers. `[expr]` is a computed key |

Template strings concatenate with `+`, so non-string values need `string(x)`, exactly as in Workflows:
`` `count: ${string(n)}` ``.

### Expressions

Operators are listed from lowest to highest precedence:

| Cirrus | Workflows | |
|---|---|---|
| `a or b`, `a \|\| b` | `or` | |
| `a and b`, `a && b` | `and` | |
| `not a`, `!a` | `not(a)` | |
| `== != < <= > >=` | same | comparisons can't be chained |
| `x in list_or_map`, `x not in y` | `in`, `not(x in y)` | |
| `+ -` | same | `+` also joins strings |
| `* / %` | same | |
| `a ~/ b` | `a // b` | integer division (`//` starts a comment in Cirrus) |
| `-a` | same | |
| `a.b`, `a[i]`, `f(x)` | same | field, index, function call |

All Workflows standard-library functions are available: `len(x)`, `keys(m)`, `default(v, d)`, `string(x)`,
`int(x)`, `map.get(m, k)`, `text.split(s, ",")`, `json.decode(b)`, `sys.get_env("GOOGLE_CLOUD_PROJECT_ID")`,
`sys.now()` and the rest. Unknown function names produce a warning.

### Variables

```js
count = 0
count += 1               // also -=, *=, /=
user.address.city = "London"
user["e-mail"] = "ada@example.com"
items[0] = "first"
```

Consecutive assignments are grouped into one `assign` step, with at most 50 per step (the Workflows limit).

### Calling functions

There are two kinds of calls, and the compiler picks the right one for you:

* **Expression functions** like `len`, `text.split` or `map.get` compute a value inside an expression
  (`${len(items)}`).
* **Step calls** run as their own `call` step: subworkflows, `http.*`, `sys.log`, `sys.sleep`, `events.*`, all
  `googleapis.*` connectors, and any function called with named arguments.

```js
resp = http.get("https://example.com/api", auth: {type: "OIDC"}, timeout: 30)
sys.log("starting", severity: "INFO")
sys.sleep(5)
job = googleapis.bigquery.v2.jobs.insert(projectId: project, body: {...})
parts = text.split(source: csv, separator: ",")     // named args: a call step
```

Positional arguments work for workflows and functions (matched against their parameters) and for the common
built-ins:

| Function | Positional parameters |
|---|---|
| `http.get/post/put/patch/delete` | `url` |
| `http.request` | `method`, `url` |
| `sys.log` | `data`, `severity` |
| `sys.sleep` / `sys.sleep_until` | `seconds` / `time` |
| `events.create_callback_endpoint` | `http_callback_method` |
| `events.await_callback` | `callback`, `timeout` |

Connectors and other functions take named arguments. Workflows requires step calls to be their own steps, so
when you use one inside an expression the compiler first stores its result in a temporary variable:

```js
status = http.get(url).code           // call step (result: _tmp1), then status = ${_tmp1.code}
return helper(1) + helper(2)          // two call steps, then return
```

The one exception is the right side of `and`/`or`. Moving the call out of the expression would make it run
every time, so the compiler reports an error there and asks you to call it in a separate statement first.

### Functions

A `workflow` becomes a subworkflow in the YAML, called with a `call` step. A `fn` doesn't: the compiler copies it
into every place that calls it, so you can move repeated code into functions without adding subworkflows.

```js
fn full_name(user) {
    return user.first + " " + user.last
}

fn call_step(name, body) {
    base = sys.get_env("STEPS_URL")
    try {
        resp = http.post(base + "/" + name, body: body, auth: {type: "OIDC", audience: base})
    } retry http.default_retry
    return resp.body
}

workflow main(args) {
    plan = call_step("plan", {prompt: args.prompt})   // the body of call_step is copied here...
    call_step("notify", {plan: plan})                 // ...and here
    return full_name(args.user)                       // becomes ${args.user.first + " " + args.user.last}
}
```

- A function whose body is just `return EXPRESSION` becomes that expression.
- Any other function's steps are copied in, with `return` assigning the caller's variable directly. Arguments that
  are constants or variables are used as they are, and string literals are joined, so the first copy above posts
  to `${base + "/plan"}`. Other arguments are evaluated once, before the body.
- Functions behave exactly like workflows: their variables are their own, renamed in the copy only when a name
  is taken, and `return` works anywhere in them.
- The compiler makes a function a subworkflow when copying can't work: when it calls itself, is passed by name
  (`retry(predicate: is_transient)`), returns from inside a `for` or `parallel`, or when the copies would make the
  definition bigger than the 128 KB that Workflows accepts.

The [reference](docs/reference.md#34-functions) has the details.

### Conditions

```js
if score >= 90 {
    grade = "A"
} else if score >= 80 {
    grade = "B"
} else {
    grade = "C"
}
```

This compiles to a `switch` step, and `else` becomes `condition: true`. When every branch is a single `goto`,
the `else` jump becomes the switch's fallthrough `next:`. Chains longer than 50 conditions are split
automatically. An `else if` condition that needs setup steps, such as a call, is evaluated only if the earlier
conditions were false.

### Loops

```js
for item in items { ... }            // for: value: item, in: ${items}
for i, item in items { ... }         // adds index: i
for n in 1..10 { ... }               // range: [1, 10] (inclusive, like Workflows)
for k in keys(my_map) { ... }        // iterate over a map's keys

while not done { ... }               // there's no YAML equivalent: compiled to switch + next
break                                // leave the innermost loop
continue                             // next iteration
```

Workflows rule: variables *created* inside a `for` loop don't exist after it. To keep a value, assign the variable
before the loop. The compiler warns when you read a variable that went out of scope this way. `while` loops
don't create a scope.

### Parallel steps

```js
profile = null
orders = []
parallel {
    branch get_profile { profile = http.get(base + "/profile").body }
    branch get_orders  { orders = http.get(base + "/orders").body }
}

results = {}
parallel(concurrency_limit: 5, exception_policy: "continueAll") for id in ids {
    results[id] = http.get(base + "/items/" + id).body
}
```

You don't write `shared:` yourself. If a branch assigns a variable that existed before the parallel step, the
compiler lists it under `shared:`. You can also add names explicitly with `parallel(shared: [a, b])`. Branches
can be named (`branch name { }`) or left anonymous. A parallel step needs 2 to 10 branches, and jumps can't leave
a branch.

### Errors

```js
try {
    resp = http.get(url)
} retry http.default_retry           // or http.default_retry_non_idempotent
except e {
    sys.log("failed: " + e.message, severity: "ERROR")
    raise e                          // re-raise
}

try {
    resp = http.get(url)
} retry(predicate: should_retry, max_retries: 5,
        backoff: {initial_delay: 1, max_delay: 60, multiplier: 2})

workflow should_retry(e) {           // a custom predicate is just a subworkflow
    return e.code in [429, 503]
}

raise "something went wrong"
raise {code: 404, message: "not found"}
```

`retry` and `except` are both optional, but a `try` needs at least one of them. `except` can be written without
a variable: `except { ... }`.

### Ending a workflow

```js
return value             // return: value
return                   // next: end
```

### Named steps and goto

Generated step names include the source line, such as `http_get_14`, so a failure in the Workflows console points
you back to your code. To choose a name yourself, wrap statements in a `step` block. Named steps are also the
targets for `goto`:

```js
step check_quota {
    quota = http.get(quota_url).body
    if quota.remaining == 0 {
        sys.sleep(60)
        goto check_quota          // next: check_quota
    }
}
```

A one-statement `step` block becomes a single step with that name, and a longer one becomes a nested `steps:`
group. `goto` can target steps in the same block or an enclosing block, but it can't jump into a nested block or
out of a `for` loop or parallel branch.

---

## Workflows YAML → Cirrus

| Workflows YAML | Cirrus |
|---|---|
| `main: params: [args]` | `workflow main(args) { }` |
| subworkflow with `params: [a, b: 1]` | `workflow name(a, b = 1) { }` |
| `assign:` | `x = value` |
| `call:` + `args:` + `result:` | `result = function(arg, name: value)` |
| `switch:` / `condition:` | `if` / `else if` / `else` |
| `next: step` / `next: end` | `goto step` / `return` |
| `next: break` / `next: continue` | `break` / `continue` |
| `for:` with `value`, `index`, `in`, `range` | `for i, v in list { }`, `for n in a..b { }` |
| `parallel:` with `branches`, `shared`, `concurrency_limit`, `exception_policy` | `parallel(...) { branch { } branch { } }` |
| `parallel:` with `for` | `parallel for v in list { }` |
| `try:` / `retry:` / `except: as:` | `try { } retry ... except e { }` |
| `raise:` | `raise value` |
| `return:` | `return value` |
| nested `steps:` | `step name { ... }` |
| `${expression}` | write the expression directly |
| `${key}: value` (dynamic map key) | `{[key]: value}` |
| *(no YAML equivalent)* | `while`, template strings, `+=`, calls inside expressions |

## Checks the compiler does

It reports these as **errors**:

- unknown `goto` targets, with a "did you mean" suggestion
- jumps that Workflows wouldn't allow
- duplicate step names, and the step names `end`, `break` and `continue`, which Workflows reserves for `next`
- `break`/`continue` outside a loop
- missing, unknown or extra arguments to workflows and functions
- `main` with more than one parameter
- parallel steps with fewer than 2 or more than 10 branches
- invalid `retry` and `parallel` options
- syntax errors, all with line and column

It reports these as **warnings**:

- variables that are never assigned (usually typos)
- variables read after the `for` loop or parallel branch that created them
- unreachable code after `return`, `raise` or `goto`
- unknown functions

## Generated code

- Step names are `<kind>_<line>`, such as `assign_12`, `http_get_15`, `if_20` or `for_31`, unless you name a
  step with `step name { }`. Steps copied from a function are named after the function's lines, with `_2`, `_3`
  for further copies.
- The compiler introduces a few variables of its own, all starting with `_`: `_tmpN` holds results of moved
  calls, `_breakN` is the exit flag of a `while` loop that uses `break`, and `_noop` fills empty blocks, since
  Workflows doesn't allow empty step lists.
- Literal strings are always quoted, and identifiers and expressions are left bare, which is Google's own style.
  The output always parses back to exactly the intended data; this is checked by a randomized round-trip test.

## How the output was verified

The test suite (`pytest tests`) checks the compiler without a Google Cloud account:

- **Official samples:** 20 samples from
  [GoogleCloudPlatform/workflows-samples](https://github.com/GoogleCloudPlatform/workflows-samples) are rewritten
  in Cirrus. The test asserts that each compiles to output *identical* to Google's published YAML (see
  `tests/test_official_samples.py`).
- **Official schema:** every example is validated against Google's Workflows JSON Schema. The test relaxes the
  schema only to accept `${...}` expressions in fields it types as plain numbers, such as `timeout`.
- **YAML round-trip:** randomized data, including YAML's tricky values (`yes`, `on`, `1e3`, `2001-01-01`,
  `${a: b}`, control and Unicode line-separator characters), always parses back unchanged.
- **Construct tests:** every language feature and compiler check has its own test.

The compiled output has not been deployed to Workflows by these tests. Two patterns that Cirrus generates are
not covered by the official samples:

- jumping from inside a nested block back to the step that encloses it, which `while`, `continue` and
  `goto` to an enclosing `step` rely on
- the `_noop` placeholder step

Deploying `examples/tour.yaml` once with `gcloud workflows deploy` is a quick end-to-end check.

## Development

```bash
pip install -e ".[test]"       # pytest, pyyaml, jsonschema
```

```bash
python -m pytest tests
```

The compiler is about 2,300 lines of dependency-free Python in [`cirrus/`](cirrus):

- `lexer.py` turns source text into tokens.
- `parser.py` is a recursive-descent parser that produces the AST defined in `nodes.py`.
- `compiler.py` turns the AST into Workflows steps.
- `yaml_emit.py` writes the YAML.
- `cli.py` is the command-line tool.

After changing the compiler, regenerate the example outputs and the YAML shown in the reference:

```bash
for f in examples/*.cirrus; do python -m cirrus build "$f" -o "${f%.cirrus}.yaml"; done
```

```bash
python tests/test_docs.py --update
```

`tests/test_docs.py` compiles every example in the reference. `tests/test_editor_vim.py` tests the Vim and Neovim
support and runs when `nvim` or `vim` is installed.

License: Apache-2.0. The test fixtures in `tests/official` and `tests/schema` are Google's, under Apache-2.0
(see `tests/official/NOTICE.md`).
