" Vim compiler file
" Compiler:   cirrus check (Cirrus to Google Cloud Workflows)
"
" :make checks the current file; errors and warnings go to the quickfix list.
" Set g:cirrus_executable when `cirrus` isn't on PATH, for example:
"   let g:cirrus_executable = 'python3 -m cirrus'

if exists('current_compiler')
  finish
endif
let current_compiler = 'cirrus'

if exists(':CompilerSet') != 2
  command -nargs=* CompilerSet setlocal <args>
endif

let s:cpo_save = &cpo
set cpo&vim

execute 'CompilerSet makeprg=' . escape(get(g:, 'cirrus_executable', 'cirrus') . ' check $* %:S', ' \|"')

" error: message
"   --> file.cirrus:12:5
CompilerSet errorformat=%Eerror:\ %m,%Wwarning:\ %m,%Z\ \ -->\ %f:%l:%c,%-G%.%#

let &cpo = s:cpo_save
unlet s:cpo_save
