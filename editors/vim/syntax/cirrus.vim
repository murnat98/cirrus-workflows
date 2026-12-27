" Vim syntax file
" Language:   Cirrus (a language that compiles to Google Cloud Workflows YAML)
" Filenames:  *.cirrus
" Reference:  docs/reference.md in the Cirrus repository
"
" Works in Neovim and in Vim 8.0 or later. Every group links to a standard
" highlight group, so any colorscheme applies; see :help cirrus-highlighting.

if exists('b:current_syntax')
  finish
endif

let s:cpo_save = &cpo
set cpo&vim

syn case match
" Multi-line strings and comments need the whole file; .cirrus files are small.
syn sync fromstart
syn spell notoplevel

" Braces of blocks and maps. Transparent: only used for folding.
syn region cirrusBlock start=/{/ end=/}/ transparent fold

" Operators. Defined before comments, so `//` and `/*` start a comment.
syn match cirrusOperator /==\|!=\|<=\|>=\|&&\|||\|[-+*/]=\|\.\.\|\~\/\|[-+*/%<>=!]/

" Map keys and named arguments: `name: value`.
syn match cirrusKey /\<\h\w*\ze\s*:/

" Numbers: 42, 3.14, 2.5e3, 1e-9.
syn match cirrusNumber /\<\d\+\>/
syn match cirrusFloat /\<\d\+\%(\.\d\+\%([eE][-+]\=\d\+\)\=\|[eE][-+]\=\d\+\)\>/

" Built-in retry policies and predicates, used without parentheses.
syn match cirrusBuiltinValue /\<http\.default_retry\%(_predicate\)\=\%(_non_idempotent\)\=\>/
syn match cirrusBuiltinValue /\<retry\.\%(always\|never\)\>/

" Calls: f(x), http.get(url), googleapis.bigquery.v2.jobs.insert(...).
syn match cirrusFunctionCall /\<\h\w*\%(\.\h\w*\)*\ze\s*(/

" Reserved keywords. Keywords take priority over the matches above.
syn keyword cirrusConditional if else
syn keyword cirrusRepeat      while for
syn keyword cirrusStatement   return raise break continue
syn keyword cirrusGoto        goto nextgroup=cirrusLabel skipwhite
syn keyword cirrusException   try
syn keyword cirrusWordOperator and or not in
syn keyword cirrusBoolean     true false
syn keyword cirrusNull        null

" Contextual keywords: only keywords where the grammar expects them, so
" `step = 1` or `retry = 3` stay ordinary variables.
syn match cirrusDefine /\<\%(workflow\|fn\)\>\ze\s\+\h\w*\s*(/ nextgroup=cirrusWorkflowName skipwhite
syn match cirrusStepKeyword /\<step\>\ze\s\+\h\w*\s*{/ nextgroup=cirrusLabel skipwhite
syn match cirrusBranchKeyword /\<branch\>\ze\s*\%(\h\w*\s*\)\={/ nextgroup=cirrusLabel skipwhite
syn match cirrusParallel /\<parallel\>\ze\s*\%([{(]\|for\>\)/
syn match cirrusRetry /\%(\%(^\|}\)\s*\)\@<=\<retry\>\ze\s*[(A-Za-z_]/
syn match cirrusExcept /\%(\%(^\|}\)\s*\)\@<=\<except\>\ze\s*\%(\h\w*\s*\)\={/
syn match cirrusWorkflowName /\h\w*/ contained
syn match cirrusLabel /\h\w*/ contained

" Strings. Escapes: \n \t \r \0 \\ \" \' \` \$ \uXXXX, and \ at the end of a
" line continues the string.
syn match cirrusEscapeError /\\./ contained
syn match cirrusEscape /\\[ntr0\\"'`$]/ contained
syn match cirrusEscape /\\u\x\{4}/ contained
syn match cirrusEscape /\\$/ contained
syn region cirrusString start=/"/ skip=/\\\\\|\\"/ end=/"\|\\\@<!$/ contains=cirrusEscape,cirrusEscapeError
syn region cirrusString start=/'/ skip=/\\\\\|\\'/ end=/'\|\\\@<!$/ contains=cirrusEscape,cirrusEscapeError
syn region cirrusString start=/"""/ skip=/\\./ end=/"""/ contains=cirrusEscape,cirrusEscapeError
syn region cirrusString start=/'''/ skip=/\\./ end=/'''/ contains=cirrusEscape,cirrusEscapeError

" Template strings: `Hello ${name}!`. Holes contain ordinary expressions.
syn region cirrusTemplate start=/`/ skip=/\\\\\|\\`/ end=/`/ contains=cirrusEscape,cirrusEscapeError,cirrusInterp
syn region cirrusInterp matchgroup=cirrusInterpDelim start=/\${/ end=/}/ contained contains=@cirrusExpr
syn region cirrusInterpBraces start=/{/ end=/}/ contained transparent contains=@cirrusExpr
syn cluster cirrusExpr contains=cirrusNumber,cirrusFloat,cirrusString,cirrusTemplate,cirrusBoolean,
      \cirrusNull,cirrusWordOperator,cirrusOperator,cirrusFunctionCall,cirrusBuiltinValue,cirrusKey,
      \cirrusInterpBraces,cirrusComment,cirrusBlockComment

" Comments: // and # to the end of the line, /* ... */ blocks (not nested).
syn keyword cirrusTodo TODO FIXME XXX NOTE contained
syn match cirrusComment /\/\/.*$/ contains=cirrusTodo,@Spell
syn match cirrusComment /#.*$/ contains=cirrusTodo,@Spell
syn region cirrusBlockComment start=/\/\*/ end=/\*\// contains=cirrusTodo,@Spell fold

hi def link cirrusComment       Comment
hi def link cirrusBlockComment  Comment
hi def link cirrusTodo          Todo
hi def link cirrusConditional   Conditional
hi def link cirrusRepeat        Repeat
hi def link cirrusParallel      Repeat
hi def link cirrusStatement     Statement
hi def link cirrusGoto          Statement
hi def link cirrusException     Exception
hi def link cirrusRetry         Exception
hi def link cirrusExcept        Exception
hi def link cirrusDefine        Keyword
hi def link cirrusStepKeyword   Keyword
hi def link cirrusBranchKeyword Keyword
hi def link cirrusWorkflowName  Function
hi def link cirrusFunctionCall  Function
hi def link cirrusLabel         Label
hi def link cirrusWordOperator  Operator
hi def link cirrusOperator      Operator
hi def link cirrusBoolean       Boolean
hi def link cirrusNull          Constant
hi def link cirrusBuiltinValue  Constant
hi def link cirrusNumber        Number
hi def link cirrusFloat         Float
hi def link cirrusString        String
hi def link cirrusTemplate      String
hi def link cirrusEscape        SpecialChar
hi def link cirrusEscapeError   Error
hi def link cirrusInterpDelim   Special
hi def link cirrusKey           Identifier

let b:current_syntax = 'cirrus'

let &cpo = s:cpo_save
unlet s:cpo_save
