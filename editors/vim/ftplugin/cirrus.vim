" Vim filetype plugin file
" Language:   Cirrus
" Filenames:  *.cirrus

if exists('b:did_ftplugin')
  finish
endif
let b:did_ftplugin = 1

let s:cpo_save = &cpo
set cpo&vim

" Comments: `gc` in Neovim, commentary-style plugins and 'formatoptions'.
setlocal commentstring=//\ %s
setlocal comments=s1:/*,mb:*,ex:*/,://,:#
setlocal formatoptions-=t formatoptions+=croql
setlocal suffixesadd=.cirrus
let b:undo_ftplugin = 'setlocal commentstring< comments< formatoptions< suffixesadd<'

" The style used by the examples and the reference: 4 spaces.
if get(g:, 'cirrus_recommended_style', 1)
  setlocal expandtab shiftwidth=4 softtabstop=4
  let b:undo_ftplugin .= ' | setlocal expandtab< shiftwidth< softtabstop<'
endif

" :make runs `cirrus check` on the file and fills the quickfix list.
if !exists('b:current_compiler')
  compiler cirrus
  let b:undo_ftplugin .= ' | setlocal makeprg< errorformat< | unlet! b:current_compiler'
endif

let &cpo = s:cpo_save
unlet s:cpo_save
