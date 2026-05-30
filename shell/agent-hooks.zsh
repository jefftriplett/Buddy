# Buddy agent completion hooks for zsh.

[[ -n "${BUDDY_AGENT_HOOKS_LOADED:-}" ]] && return 0
export BUDDY_AGENT_HOOKS_LOADED=1

: "${BUDDY_ROOT:=/Users/tom/dev/Sites/Buddy}"
_buddy_wrap_cmd="$BUDDY_ROOT/tools/buddy_wrap.py"
_buddy_notify_cmd="$BUDDY_ROOT/tools/buddy_notify.py"

_buddy_first_executable() {
  local candidate
  for candidate in "$@"; do
    [[ -n "$candidate" && -x "$candidate" ]] && {
      print -r -- "$candidate"
      return 0
    }
  done
  return 1
}

_buddy_real_codex() {
  _buddy_first_executable \
    "${BUDDY_REAL_CODEX:-}" \
    /opt/homebrew/bin/codex \
    /usr/local/bin/codex \
    "$HOME/.local/bin/codex"
}

_buddy_real_claude() {
  _buddy_first_executable \
    "${BUDDY_REAL_CLAUDE:-}" \
    /opt/homebrew/bin/claude \
    /usr/local/bin/claude \
    "$HOME/.local/bin/claude"
}

_buddy_real_pi() {
  _buddy_first_executable \
    "${BUDDY_REAL_PI:-}" \
    "$HOME/.local/bin/pi" \
    /opt/homebrew/bin/pi \
    /usr/local/bin/pi
}

_buddy_run_wrapped() {
  local agent="$1"
  shift
  local real="$1"
  shift

  if [[ -x "$_buddy_wrap_cmd" ]]; then
    "$_buddy_wrap_cmd" --agent "$agent" -- "$real" "$@"
  else
    "$real" "$@"
  fi
}

codex() {
  local real
  real="$(_buddy_real_codex)" || {
    print -u2 "codex: real executable not found"
    return 127
  }

  if [[ -x "$_buddy_wrap_cmd" ]]; then
    "$_buddy_wrap_cmd" --agent codex --watch-handles-done -- "$real" "$@"
  else
    "$real" "$@"
  fi
}

claude() {
  local real
  real="$(_buddy_real_claude)" || {
    print -u2 "claude: real executable not found"
    return 127
  }
  if [[ -x "$_buddy_wrap_cmd" ]]; then
    "$_buddy_wrap_cmd" --agent claude --watch-handles-done -- "$real" "$@"
  else
    "$real" "$@"
  fi
}

pi() {
  local real
  real="$(_buddy_real_pi)" || {
    print -u2 "pi: real executable not found"
    return 127
  }
  if [[ -x "$_buddy_wrap_cmd" ]]; then
    "$_buddy_wrap_cmd" --agent pi --watch-handles-done -- "$real" "$@"
  else
    "$real" "$@"
  fi
}

buddy-ping() {
  [[ -x "$_buddy_notify_cmd" ]] && "$_buddy_notify_cmd" ping --agent "${1:-shell}" --cwd "$PWD"
}

buddy-done() {
  [[ -x "$_buddy_notify_cmd" ]] && "$_buddy_notify_cmd" done --agent "${1:-shell}" --cwd "$PWD"
}
