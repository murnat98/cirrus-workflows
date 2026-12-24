" Vim indent file
" Language:   Cirrus
" Filenames:  *.cirrus
"
" Rules:
"  - inside { } the indent grows by 'shiftwidth'
"  - after an unclosed ( or [ followed by text, lines line up with that text;
"    when the bracket ends the line, they are indented by 'shiftwidth'
"  - a line starting with } ) or ] lines up with the line that opened it
"  - a line after one that ends with an operator (+, and, =, ...) is a
"    continuation and gets one extra 'shiftwidth'
"  - lines inside multi-line strings and comments are left alone

if exists('b:did_indent')
  finish
endif
let b:did_indent = 1

setlocal autoindent nolisp nosmartindent nocindent
setlocal indentexpr=GetCirrusIndent(v:lnum)
setlocal indentkeys=0{,0},0),0],!^F,o,O
let b:undo_indent = 'setlocal autoindent< lisp< smartindent< cindent< indentexpr< indentkeys<'

if exists('*GetCirrusIndent')
  finish
endif

let s:cpo_save = &cpo
set cpo&vim

" Brackets inside strings, templates and comments don't count.
let s:skip = 'synIDattr(synID(line("."), col("."), 0), "name") =~# '
      \ . '"^cirrus\\%(String\\|Template\\|Interp\\|Escape\\|Comment\\|BlockComment\\|Todo\\)"'
let s:open = '[[({]'
let s:close = '[])}]'

" Is the start of line {lnum} inside a string, template or comment that began
" on an earlier line?
function! s:InMultiline(lnum) abort
  let prev = a:lnum - 1
  if prev < 1
    return 0
  endif
  for id in synstack(prev, col([prev, '$']))
    if synIDattr(id, 'name') =~# '^cirrus\%(String\|Template\|BlockComment\)$'
      return 1
    endif
  endfor
  return 0
endfunction

" Position of the innermost bracket still open before the cursor.
function! s:OpenBracket() abort
  return searchpairpos(s:open, '', s:close, 'bnW', s:skip)
endfunction

" Follow closing brackets at the start of a line back to the line that opened
" them, so `} else {` belongs to the `if` line.
function! s:LineStart(lnum) abort
  let lnum = a:lnum
  for _ in range(100)
    let ccol = match(getline(lnum), '^\s*\zs' . s:close) + 1
    if ccol == 0
      break
    endif
    call cursor(lnum, ccol)
    let [l, c] = s:OpenBracket()
    if l == 0 || l >= lnum
      break
    endif
    let lnum = l
  endfor
  return lnum
endfunction

" Does line {lnum} end with an operator, ignoring a trailing comment?
function! s:EndsWithOperator(lnum) abort
  let line = getline(a:lnum)
  let c = strlen(line)
  while c > 0 && (line[c - 1] =~# '\s'
        \ || synIDattr(synID(a:lnum, c, 0), 'name') =~# '^cirrus\%(Comment\|BlockComment\|Todo\)$')
    let c -= 1
  endwhile
  if c == 0 || synIDattr(synID(a:lnum, c, 0), 'name') =~# '^cirrus\%(String\|Template\|Escape\)'
    return 0
  endif
  return strpart(line, 0, c) =~# '\%([-+*/%<>=:]\|&&\|||\|\<and\|\<or\|\<in\)$'
endfunction

function! GetCirrusIndent(lnum) abort
  if s:InMultiline(a:lnum)
    return -1
  endif
  let prev = prevnonblank(a:lnum - 1)
  if prev == 0
    return 0
  endif
  let sw = shiftwidth()

  " A closing bracket lines up with the line holding its opening bracket.
  let ccol = match(getline(a:lnum), '^\s*\zs' . s:close) + 1
  if ccol > 0
    call cursor(a:lnum, ccol)
    let [l, c] = s:OpenBracket()
    return l > 0 ? indent(s:LineStart(l)) : 0
  endif

  call cursor(a:lnum, 1)
  let [l, c] = s:OpenBracket()
  if l == 0
    let ind = 0
  else
    let text = getline(l)
    let rest = strpart(text, c)
    if text[c - 1] !=# '{' && rest !~# '^\s*\%(//\|#\|/\*\|$\)'
      " Line up with the first item after `(` or `[`.
      return strdisplaywidth(strpart(text, 0, c + strlen(matchstr(rest, '^\s*'))))
    endif
    let ind = indent(s:LineStart(l)) + sw
  endif

  if s:EndsWithOperator(prev)
    let ind += sw
  endif
  return ind
endfunction

let &cpo = s:cpo_save
unlet s:cpo_save
