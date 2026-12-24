#!/bin/sh
# Select + X belongs to the panel when it was chosen as its buttons:  hotkeys.sh fit   (free | back: do it, undo it)
# "free" takes that combination out of the emulators that use it and notes every line it changed; "back" restores those lines.
U="${QP_HOME:-/home/ark}"; ROOT="${QP_ROOT:-}"; LIST="$U/.config/quickpanel/taken-hotkeys"
TAB="$(printf '\t')"

# put FILE KEY NEWLINE: replaces the line that starts with "KEY =", keeping the file's owner and rights
put() {
  t=$(mktemp "$1.XXXXXX") || return 1
  K="$2" N="$3" awk 'BEGIN{k=ENVIRON["K"];n=ENVIRON["N"]} index($0,k" =")==1{print n;next} {print}' "$1" > "$t"
  if [ -s "$t" ]; then chown --reference="$1" "$t" 2>/dev/null; chmod --reference="$1" "$t"; mv "$t" "$1"; else rm -f "$t"; return 1; fi
}
# take FILE KEY OLDLINE NEWLINE
take() {
  put "$1" "$2" "$4" || return
  printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$LIST"; echo "Select + X freed: $2 ($1)"
}
value() { sed -n "s/^$2 *= *\"\{0,1\}\([^\"]*\)\"\{0,1\} *\$/\1/p" "$1" | head -1; }
number() { case "$1" in ''|*[!0-9]*) return 1;; esac; }

free() {
  mkdir -p "${LIST%/*}"; [ -f "$LIST" ] || : > "$LIST"
  pgrep -x retroarch >/dev/null 2>&1 && echo "note: RetroArch is running and writes its settings when it ends; run this again afterwards"
  x=; s=
  for f in "$U"/.config/retroarch*/retroarch.cfg; do
    [ -f "$f" ] || continue
    x=$(value "$f" input_player1_x_btn); s=$(value "$f" input_player1_select_btn)
    number "$x" && [ "$(value "$f" input_enable_hotkey_btn)" = "$s" ] || continue
    grep -E "^input_[a-z0-9_]+_btn = \"$x\"" "$f" | grep -vE '^input_(player|enable_hotkey)' | while IFS= read -r l; do k="${l%% =*}"; take "$f" "$k" "$l" "$k = \"nul\""; done
  done
  # PPSSPP: "Next Slot = 10-196:10-191"; the triangle sits where X is
  find "$ROOT"/opt/ppsspp "$ROOT"/roms*/psp "$U"/.config -maxdepth 7 -iname controls.ini -type f 2>/dev/null | while IFS= read -r f; do
    ps=$(value "$f" Select | tr ',' '\n' | grep '^10-' | head -1); px=$(value "$f" Triangle | tr ',' '\n' | grep '^10-' | head -1)
    [ -n "$ps" ] && [ -n "$px" ] || continue
    grep -E "= *(.*,)?$ps:$px(,|\$)" "$f" | while IFS= read -r l; do k="${l%% =*}"; r=$(printf '%s' "${l#*= }" | tr ',' '\n' | grep -vx "$ps:$px" | paste -sd, -); take "$f" "$k" "$l" "$k = $r"; done
  done
  # Mupen64Plus: Joy Mapping Load State = "J0B12/B2"
  f="$U/.config/mupen64plus/mupen64plus.cfg"
  if [ -f "$f" ] && number "$x" && number "$s"; then grep -E "^Joy Mapping .* = \"J[0-9]B$s/B$x\"" "$f" | while IFS= read -r l; do k="${l%% =*}"; take "$f" "$k" "$l" "$k = \"\""; done; fi
  chown --reference="$U" "${LIST%/*}" "$LIST" 2>/dev/null; return 0
}
back() {
  [ -f "$LIST" ] || return 0
  while IFS="$TAB" read -r f k l; do [ -f "$f" ] && put "$f" "$k" "$l" && echo "given back: $k ($f)"; done < "$LIST"; rm -f "$LIST"
}
# Start + X, the panel's own choice, is used by no emulator: then nothing is taken and what was taken before goes back
fit() { case "$(sed -n 's/^combo=//p' "$U/.config/quickpanel/conf" 2>/dev/null)" in SELECT+X|X+SELECT) free;; *) back;; esac; }
case "$1" in free|back|fit) "$1";; *) echo "hotkeys.sh fit | free | back"; exit 2;; esac
