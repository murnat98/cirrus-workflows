# Cirrus for Neovim and Vim

Syntax highlighting, indentation, comment settings and `:make` for `.cirrus` files. These are plain Vim runtime
files, so they work in any Neovim and in Vim 8.0 or later, with no dependencies.

## Install

The instructions assume this repository is cloned at `~/src/cirrus-workflows`. Change the path to match yours.

**Neovim with [lazy.nvim](https://github.com/folke/lazy.nvim)**: add this to your plugin specs:

```lua
{ dir = "~/src/cirrus-workflows/editors/vim", name = "cirrus.vim", ft = "cirrus" },
```

**Neovim without a plugin manager**: link the directory into a package:

```bash
mkdir -p ~/.local/share/nvim/site/pack/cirrus/start
```

```bash
ln -s ~/src/cirrus-workflows/editors/vim ~/.local/share/nvim/site/pack/cirrus/start/cirrus
```

**Vim**: the same, in Vim's package directory:

```bash
mkdir -p ~/.vim/pack/cirrus/start && ln -s ~/src/cirrus-workflows/editors/vim ~/.vim/pack/cirrus/start/cirrus
```

Open a `.cirrus` file and check with `:set filetype?`, which should print `filetype=cirrus`. Run
`:helptags ALL` once to make `:help cirrus` available; lazy.nvim does this for you.

If you use nvim-treesitter, nothing needs to change. Neovim uses this syntax file because there's no tree-sitter
parser for Cirrus.

## What you get

- **Highlighting** of keywords, workflow and function names, step names (after `step`, `branch` and `goto`), function and
  connector calls (`googleapis.bigquery.v2.jobs.insert(...)`), map keys and named arguments, numbers, strings,
  escape sequences, and comments with `TODO`/`FIXME`. Invalid escapes such as `"\q"` show as errors. Inside
  template strings, the `${...}` holes are highlighted as code. Words that are keywords only in some positions
  (`workflow`, `fn`, `step`, `parallel`, `branch`, `retry`, `except`) are highlighted only there, so `step = 1` stays an
  ordinary variable.
- **Indentation** in the style of the examples: `{ }` blocks indent by 4, arguments after an open `(` line up,
  and a line after a trailing operator (`+`, `and`, `=`) is indented as a continuation. Typing `}` at the start of a
  line dedents it, and `gg=G` re-indents a file. Lines inside multi-line strings are left alone.
- **Comments**: `commentstring` is `// %s`, so Neovim's built-in `gc`/`gcc` toggles comments.
- **`:make`** runs `cirrus check` on the file and puts errors and warnings in the quickfix list (`:copen`, `]q`).
- **Folding** of blocks with `:setlocal foldmethod=syntax`.

To check a file every time you save it, add this to your Neovim config. The quickfix window opens when there are
errors or warnings, and the cursor stays in your file:

```lua
vim.api.nvim_create_autocmd("BufWritePost", {
  pattern = "*.cirrus",
  callback = function()
    local win = vim.api.nvim_get_current_win()
    vim.cmd("silent make!")
    vim.cmd("cwindow")
    vim.api.nvim_set_current_win(win)
  end,
})
```

## Options

| Variable | Default | Meaning |
|---|---|---|
| `g:cirrus_recommended_style` | `1` | Use 4-space indentation with `expandtab`. Set it to `0` to keep your own settings. |
| `g:cirrus_executable` | `"cirrus"` | The compiler command `:make` runs, for example `"python3 -m cirrus"` when the package isn't installed. |

Set them before a `.cirrus` file is opened, for example `vim.g.cirrus_executable = "python3 -m cirrus"` in
`init.lua`.

## Colors

Every syntax group links to a standard highlight group, so your colorscheme applies. To change one, link or
color it yourself, for example in `init.lua`:

```lua
vim.api.nvim_set_hl(0, "cirrusKey", { link = "@property" })
vim.api.nvim_set_hl(0, "cirrusLabel", { link = "Special" })
```

| Group | Default link | Highlights |
|---|---|---|
| `cirrusDefine` | `Keyword` | `workflow`, `fn` |
| `cirrusWorkflowName` | `Function` | the name in `workflow name(...)` and `fn name(...)` |
| `cirrusStepKeyword`, `cirrusBranchKeyword` | `Keyword` | `step`, `branch` |
| `cirrusLabel` | `Label` | step and branch names, `goto` targets |
| `cirrusConditional` | `Conditional` | `if`, `else` |
| `cirrusRepeat`, `cirrusParallel` | `Repeat` | `for`, `while`, `parallel` |
| `cirrusStatement`, `cirrusGoto` | `Statement` | `return`, `raise`, `break`, `continue`, `goto` |
| `cirrusException`, `cirrusRetry`, `cirrusExcept` | `Exception` | `try`, `retry`, `except` |
| `cirrusWordOperator` | `Operator` | `and`, `or`, `not`, `in` |
| `cirrusOperator` | `Operator` | `+ - * / % ~/ == != < <= > >= && \|\| ! = += ..` and the rest |
| `cirrusFunctionCall` | `Function` | `len(...)`, `http.get(...)`, calls to your functions and workflows |
| `cirrusBuiltinValue` | `Constant` | `http.default_retry` and the other built-in retry policies |
| `cirrusKey` | `Identifier` | `name:` in maps and named arguments |
| `cirrusBoolean` | `Boolean` | `true`, `false` |
| `cirrusNull` | `Constant` | `null` |
| `cirrusNumber`, `cirrusFloat` | `Number`, `Float` | `42`, `2.5e3` |
| `cirrusString`, `cirrusTemplate` | `String` | `"..."`, `'...'`, `"""..."""`, `` `...` `` |
| `cirrusEscape` | `SpecialChar` | `\n`, `\u00e9`, ... |
| `cirrusEscapeError` | `Error` | invalid escapes |
| `cirrusInterpDelim` | `Special` | `${` and `}` around template holes |
| `cirrusComment`, `cirrusBlockComment` | `Comment` | `// ...`, `# ...`, `/* ... */` |
| `cirrusTodo` | `Todo` | `TODO`, `FIXME`, `XXX`, `NOTE` in comments |

## Files

| File | Purpose |
|---|---|
| `ftdetect/cirrus.vim` | sets `filetype=cirrus` for `*.cirrus` |
| `syntax/cirrus.vim` | highlighting |
| `indent/cirrus.vim` | indentation |
| `ftplugin/cirrus.vim` | comments, indentation width, `:make` |
| `compiler/cirrus.vim` | `makeprg` and `errorformat` for `cirrus check` |
| `doc/cirrus.txt` | `:help cirrus` |

`tests/test_editor_vim.py` checks this plugin against the compiler. It confirms that the syntax file knows every
keyword the lexer has, checks the highlight groups, re-indents every example from flat text, and parses `:make`
output. It runs in Neovim or Vim, whichever is installed.
