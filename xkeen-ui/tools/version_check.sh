#!/bin/sh
# version_check.sh - Check local versions of Xkeen components and list
# installed Entware packages.

NC='\033[0m'
RED='\033[0;31m'
GRN='\033[0;32m'
YLW='\033[0;33m'
CYN='\033[0;36m'
B_RED='\033[1;31m'
B_GRN='\033[1;32m'
B_YLW='\033[1;33m'
B_BLU='\033[1;34m'
B_CYN='\033[1;36m'
B_WHT='\033[1;37m'

_out() { printf '%b\n' "$*"; }
has_cmd() { command -v "$1" >/dev/null 2>&1; }

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd)
if [ -n "$SCRIPT_DIR" ]; then
  UI_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." 2>/dev/null && pwd)
else
  UI_DIR=""
fi
[ -n "$UI_DIR" ] || UI_DIR="/opt/etc/xkeen-ui"

CACHE_DIR="${XKEEN_UI_CACHE_DIR:-/opt/var/cache/xkeen-ui}"
CACHE_SCHEMA="${XKEEN_UI_CACHE_NS:-v2}"
case "$CACHE_SCHEMA" in *[!A-Za-z0-9._-]*) CACHE_SCHEMA=v2 ;; esac
CACHE_PREFIX="$CACHE_DIR/version-check_${CACHE_SCHEMA}_"
CACHE_TTL=43200
STATE_DIR="${XKEEN_UI_STATE_DIR:-${XKEEN_UI_DIR:-$UI_DIR}}"

ensure_cache_dir() {
  [ -d "$CACHE_DIR" ] || mkdir -p "$CACHE_DIR" 2>/dev/null
}

http_get() {
  url="$1"
  timeout="${2:-10}"

  if has_cmd curl; then
    curl -fsL --connect-timeout 4 --max-time "$timeout" "$url" 2>/dev/null
  elif has_cmd wget; then
    wget -q -O - --timeout="$timeout" "$url" 2>/dev/null
  else
    return 1
  fi
}

# Запрос к GitHub API. Необязательный токен XKEEN_UI_GITHUB_TOKEN поднимает
# лимит и уходит только на api.github.com.
github_api_get() {
  url="$1"
  timeout="${2:-10}"

  if [ -z "$XKEEN_UI_GITHUB_TOKEN" ]; then
    http_get "$url" "$timeout"
    return $?
  fi

  if has_cmd curl; then
    curl -fsL --connect-timeout 4 --max-time "$timeout" \
      -H "Authorization: Bearer $XKEEN_UI_GITHUB_TOKEN" "$url" 2>/dev/null
  elif has_cmd wget; then
    wget -q -O - --timeout="$timeout" \
      --header="Authorization: Bearer $XKEEN_UI_GITHUB_TOKEN" "$url" 2>/dev/null
  else
    return 1
  fi
}

# Тег последнего стабильного релиза из перенаправления
# github.com/<repo>/releases/latest — это не запрос к API.
github_latest_tag_from_web() {
  repo="$1"
  timeout="${2:-10}"

  has_cmd curl || return 1

  curl -fsI --connect-timeout 4 --max-time "$timeout" \
    "https://github.com/${repo}/releases/latest" 2>/dev/null | \
    tr -d '\r' | \
    sed -n 's#^[Ll]ocation:[[:space:]]*.*/releases/tag/\([^/?[:space:]]*\).*#\1#p' | \
    head -n 1
}

read_cache() {
  key="$1"
  cache_file="${CACHE_PREFIX}${key}"
  [ -f "$cache_file" ] && [ ! -L "$cache_file" ] || return 1

  # Entware BusyBox may have stat without format flags.
  file_ts=$(date -r "$cache_file" +%s 2>/dev/null) || return 1
  now_ts=$(date +%s 2>/dev/null) || return 1
  age=$((now_ts - file_ts))
  [ "$age" -ge 0 ] && [ "$age" -lt "$CACHE_TTL" ] || return 1

  cat "$cache_file" 2>/dev/null
}

write_cache() {
  key="$1"
  value="$2"
  ensure_cache_dir || return 1
  cache_file="${CACHE_PREFIX}${key}"
  [ ! -L "$cache_file" ] || return 1
  printf '%s' "$value" > "$cache_file" 2>/dev/null
}

clear_cache() {
  for file in "${CACHE_PREFIX}"github_stable_* "${CACHE_PREFIX}"github_panel_stable_* \
      "${CACHE_PREFIX}"github_prerelease_* \
      "${CACHE_PREFIX}"github_beta_jameszeroX_XKeen; do
    [ -f "$file" ] && [ ! -L "$file" ] || continue
    rm -f -- "$file" || return 1
  done
}

trim_text() {
  printf '%s\n' "$1" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//'
}

extract_version() {
  printf '%s\n' "$1" | awk '
    match($0, /[0-9]+(\.[0-9]+)+/) {
      print substr($0, RSTART, RLENGTH)
      exit
    }
  '
}

extract_semver() {
  printf '%s\n' "$1" | sed -nE 's/^[vV]?([0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?(\+[A-Za-z0-9.-]+)?)$/\1/p'
}

panel_python() {
  code="$1"
  shift
  interpreter=python3
  has_cmd python3 || interpreter=python
  "$interpreter" -I -B -c "import sys
sys.path.insert(0, sys.argv.pop(1))
$code" "$UI_DIR" "$@"
}

extract_version_with_suffix() {
  printf '%s\n' "$1" | awk '
    match($0, /[0-9]+(\.[0-9]+)+([[:space:]]+[[:alnum:]_.-]+)*/) {
      print substr($0, RSTART, RLENGTH)
      exit
    }
  '
}

json_field() {
  key="$1"
  file="$2"
  [ -f "$file" ] || return 1
  sed -n "s/.*\"$key\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$file" 2>/dev/null | head -n 1
}

compare_versions() {
  ver_a=$(extract_version "$1")
  ver_b=$(extract_version "$2")

  if [ -z "$ver_a" ] || [ -z "$ver_b" ]; then
    printf '0'
    return 0
  fi

  awk -v a="$ver_a" -v b="$ver_b" '
    BEGIN {
      na = split(a, A, ".")
      nb = split(b, B, ".")
      max = (na > nb ? na : nb)

      for (i = 1; i <= max; i++) {
        va = (i <= na ? A[i] + 0 : 0)
        vb = (i <= nb ? B[i] + 0 : 0)

        if (va < vb) {
          print -1
          exit
        }
        if (va > vb) {
          print 1
          exit
        }
      }

      print 0
    }
  '
}

build_info_candidates() {
  printf '%s\n' \
    "$STATE_DIR/BUILD.json" \
    "$UI_DIR/BUILD.json" \
    "/opt/etc/xkeen-ui/BUILD.json" \
    "/opt/share/www/custom/xkeen-ui/BUILD.json"
}

panel_metadata_candidates() {
  printf '%s\n' \
    "$UI_DIR/package.json" \
    "/opt/etc/xkeen-ui/package.json" \
    "/opt/share/www/custom/xkeen-ui/package.json" \
    "$UI_DIR/version.txt" \
    "/opt/etc/xkeen-ui/version.txt" \
    "/opt/share/www/custom/xkeen-ui/version.txt"
}

get_github_latest() {
  repo="$1"
  channel="${2:-stable}"
  printf '%s\n' "$repo" | grep -Eq '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$' || return 1
  cache_key="github_${channel}_$(printf '%s' "$repo" | tr '/' '_')"

  cached=$(read_cache "$cache_key")
  if [ -n "$cached" ]; then
    printf '%s' "$cached"
    return 0
  fi

  if [ "$channel" = "prerelease" ]; then
    ver=$(github_api_get "https://api.github.com/repos/${repo}/releases?per_page=10" 12 | \
      panel_python 'import json
from services.module_catalog_client import parse_latest_prerelease
print(parse_latest_prerelease(json.load(sys.stdin)))' 2>/dev/null)
  else
    # Сначала без GitHub API: его анонимный лимит — 60 запросов в час на адрес.
    tag=$(github_latest_tag_from_web "$repo" 12)
    if [ -z "$tag" ]; then
      json=$(github_api_get "https://api.github.com/repos/${repo}/releases/latest" 12)
      tag=$(printf '%s' "$json" | tr ',' '\n' | \
        sed -n 's/.*"tag_name":[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
    fi
    if [ -z "$tag" ] && [ "$channel" = "stable" ]; then
      json=$(github_api_get "https://api.github.com/repos/${repo}/tags?per_page=1" 12)
      tag=$(printf '%s' "$json" | tr ',' '\n' | \
        sed -n 's/.*"name":[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
    fi
    case "$channel" in
      panel_stable)
        ver=$(extract_semver "$tag")
        case "${ver%%+*}" in *-*) return 1 ;; esac
        ;;
      *) ver=$(extract_version "$tag") ;;
    esac
  fi

  [ -n "$ver" ] || return 1
  write_cache "$cache_key" "$ver"
  printf '%s' "$ver"
}

# Получить версию XKeen Beta из test/README.md в репозитории
get_xkeen_beta_version() {
  repo="$1"
  cache_key="github_beta_$(printf '%s' "$repo" | tr '/:' '__')"

  cached=$(read_cache "$cache_key")
  if [ -n "$cached" ]; then
    printf '%s' "$cached"
    return 0
  fi

  readme=$(http_get "https://raw.githubusercontent.com/${repo}/main/test/README.md" 10)
  if [ -n "$readme" ]; then
    # Парсим "## XKeen 2.0 Beta" → "2.0 Beta"
    beta_ver=$(printf '%s\n' "$readme" | sed -n 's/^##[[:space:]]*[Xx][Kk]een[[:space:]]*\(.*\)/\1/p' | head -n 1)
    beta_ver=$(trim_text "$beta_ver")
    if [ -n "$beta_ver" ]; then
      write_cache "$cache_key" "$beta_ver"
      printf '%s' "$beta_ver"
      return 0
    fi
  fi

  return 1
}

xkeen_version_line() {
  # XKeen can print a blank line and ANSI colours before the version banner.
  awk '
    { gsub(/\033\[[0-9;]*[a-zA-Z]/, "") }
    tolower($0) ~ /^[[:space:]]*xkeen[[:space:]]/ && /[0-9]+\.[0-9]+/ { print; exit }
    /^[[:space:]]*v?[0-9]+\.[0-9]+/ { print; exit }
  '
}

get_local_xkeen_version() {
  line=""
  display=""

  if has_cmd xkeen; then
    line=$(xkeen -v 2>/dev/null | xkeen_version_line)
    [ -z "$line" ] && line=$(xkeen --version 2>/dev/null | xkeen_version_line)
  fi

  if [ -z "$line" ] && [ -x /opt/sbin/xkeen ]; then
    line=$(/opt/sbin/xkeen -v 2>/dev/null | xkeen_version_line)
    [ -z "$line" ] && line=$(/opt/sbin/xkeen --version 2>/dev/null | xkeen_version_line)
  fi

  if [ -n "$line" ]; then
    display=$(printf '%s\n' "$line" | sed 's/[[:space:]]*(.*$//')
    display=$(extract_version_with_suffix "$display")
    display=$(trim_text "$display")
    [ -n "$display" ] && {
      printf '%s' "$display"
      return 0
    }
  fi

  if [ -r /opt/sbin/xkeen ] && head -n 1 /opt/sbin/xkeen 2>/dev/null | grep -q '^#!'; then
    display=$(sed -n "s/^[[:space:]]*XKEEN_VERSION=[\"']\([^\"']*\)[\"'].*/\1/p" /opt/sbin/xkeen 2>/dev/null | head -n 1)
    display=$(trim_text "$display")
    [ -n "$display" ] && {
      printf '%s' "$display"
      return 0
    }
  fi

  return 1
}

get_local_xkeen_ui_version() {
  while IFS= read -r f; do
    ver=$(json_field version "$f")
    ver=$(extract_semver "$(trim_text "$ver")")
    [ -n "$ver" ] && {
      printf '%s' "$ver"
      return 0
    }
  done <<EOF
$(build_info_candidates)
EOF

  while IFS= read -r f; do
    case "$f" in
      *.json)
        ver=$(json_field version "$f")
        ;;
      *)
        ver=$(head -n 1 "$f" 2>/dev/null)
        ;;
    esac
    ver=$(extract_semver "$(trim_text "$ver")")

    [ -n "$ver" ] && {
      printf '%s' "$ver"
      return 0
    }
  done <<EOF
$(panel_metadata_candidates)
EOF

  return 1
}

get_panel_channel() {
  channel_file="$STATE_DIR/module-update-channel.json"
  if [ -f "$channel_file" ]; then
    channel=$(panel_python 'from pathlib import Path
from services.module_update_channel import read_channel
print(read_channel(Path(sys.argv[1])))' "$STATE_DIR" 2>/dev/null)
    [ -n "$channel" ] || channel=$(json_field channel "$channel_file")
  else
    channel="$XKEEN_UI_UPDATE_CHANNEL"
  fi
  case "$channel" in
    prerelease|beta) printf 'prerelease' ;;
    *) printf 'stable' ;;
  esac
}

get_core_profile() {
  panel_python 'import json
from pathlib import Path
path = Path(sys.argv[1]) / "core-profiles" / "state.json"
state = json.loads(path.read_text(encoding="utf-8")).get(sys.argv[2], {}) if path.exists() else {}
selected = state.get("selected_profile_id")
installed = state.get("installed_profile_id")
profile = selected if state.get("selected_explicit") or not installed else installed
if not state.get("selected_explicit") and not installed and "alpha-" in sys.argv[3].lower():
    profile = "official-prerelease"
print(profile or "official")
print(installed or "")' "$STATE_DIR" "$1" "$2" 2>/dev/null
}

get_local_xkeen_ui_repo() {
  if [ -n "$XKEEN_UI_UPDATE_REPO" ]; then
    printf '%s' "$XKEEN_UI_UPDATE_REPO"
    return 0
  fi

  while IFS= read -r f; do
    repo=$(json_field repo "$f")
    repo=$(trim_text "$repo")
    [ -n "$repo" ] && {
      printf '%s' "$repo"
      return 0
    }
  done <<EOF
$(build_info_candidates)
EOF

  printf '%s' "umarcheh001/Xkeen-UI"
}

get_local_xray_version() {
  line=""

  if has_cmd xray; then
    line=$(xray version 2>/dev/null | head -n 1)
  fi

  if [ -z "$line" ] && [ -x /opt/bin/xray ]; then
    line=$(/opt/bin/xray version 2>/dev/null | head -n 1)
  fi

  ver=$(extract_version "$line")
  [ -n "$ver" ] && {
    printf '%s' "$ver"
    return 0
  }

  return 1
}

get_local_mihomo_version() {
  line=""

  if has_cmd mihomo; then
    line=$(mihomo -v 2>/dev/null | head -n 1)
  fi

  if [ -z "$line" ] && [ -x /opt/bin/mihomo ]; then
    line=$(/opt/bin/mihomo -v 2>/dev/null | head -n 1)
  fi

  ver=$(printf '%s\n' "$line" | sed -nE 's/.*(alpha-[0-9a-f]{6,}|patched-[0-9.]+-[0-9a-f]{6,}).*/\1/p')
  [ -n "$ver" ] || ver=$(extract_version "$line")
  [ -n "$ver" ] && {
    printf '%s' "$ver"
    return 0
  }

  return 1
}

get_kernel_version() {
  ver=$(uname -r 2>/dev/null)
  [ -n "$ver" ] && {
    printf '%s' "$ver"
    return 0
  }

  return 1
}

get_firmware_version() {
  fw=""

  if has_cmd curl; then
    xkeen_config_file="${XKEEN_CONFIG_FILE:-/opt/etc/xkeen/xkeen.json}"
    rci_token=""
    if [ -r "$xkeen_config_file" ]; then
      rci_token=$(sed \
        -e ':a; s:/\*[^*]*\*[^/]*\*/::g; ta' \
        -e 's/^[[:space:]]*\/\/.*$//' \
        -e 's/[[:space:]]\{1,\}\/\/.*$//' \
        "$xkeen_config_file" 2>/dev/null \
        | sed -n 's/.*"rci_token"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' \
        | head -n 1)
    fi
    if [ -n "$rci_token" ]; then
      json=$(curl -fsL --connect-timeout 2 --max-time 5 -H "X-Ndma-Tkn: $rci_token" "http://localhost:79/rci/show/version" 2>/dev/null)
    else
      json=$(curl -fsL --connect-timeout 2 --max-time 5 "http://localhost:79/rci/show/version" 2>/dev/null)
    fi
    if [ -n "$json" ]; then
      fw=$(printf '%s' "$json" | tr ',' '\n' | \
        sed -n 's/^[[:space:]]*"title"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | \
        awk 'NR==1{print; exit}')
    fi
  fi

  if [ -z "$fw" ] && has_cmd ndmc; then
    fw=$(ndmc -c 'show version' 2>/dev/null | awk -F': ' '/title/ {print $2; exit}')
  fi

  [ -n "$fw" ] && {
    printf '%s' "$fw"
    return 0
  }

  return 1
}

get_entware_package_count() {
  if ! has_cmd opkg; then
    return 1
  fi

  count=$(opkg list-installed 2>/dev/null | wc -l | tr -d ' ')
  [ -n "$count" ] && {
    printf '%s' "$count"
    return 0
  }

  return 1
}

get_entware_packages() {
  if ! has_cmd opkg; then
    return 1
  fi

  opkg list-installed 2>/dev/null | \
    awk -F ' - ' '
      NF >= 2 {
        name = $1
        ver = $2
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", ver)

        if (name != "") {
          if (ver == "") ver = "-"
          print name "\t" ver
        }
      }
    ' | sort
}

section_header() {
  title="$1"
  color="${2:-$B_CYN}"
  bar="══════════════════════════════════════════════════════"

  _out ""
  _out "${color}╔${bar}╗${NC}"
  _out "${color}║${NC}   ${color}${title}\033[56G${color}║${NC}"
  _out "${color}╚${bar}╝${NC}"
}

print_local_line() {
  label="$1"
  value="$2"

  [ -n "$value" ] || return 0
  if [ "$records" = 1 ]; then
    printf 'local\t%s\t%s\n' "$label" "$value"
    return 0
  fi
  printf "  ${B_WHT}%-16s${NC} ${CYN}%s${NC}\n" "$label" "$value"
}

print_component() {
  name="$1"
  local_ver="$2"
  remote_ver="$3"
  if [ "$records" = 1 ] && { [ -z "$local_ver" ] || [ -z "$remote_ver" ]; }; then
    printf 'version\t%s\t%s\t\tunknown\n' "$name" "$local_ver"
    return 0
  fi

  if [ -z "$local_ver" ]; then
    printf "  ${B_WHT}%-16s${NC} ${YLW}не установлен${NC}\n" "$name"
    return 0
  fi

  if [ -z "$remote_ver" ]; then
    if [ "$offline" = "1" ]; then
      print_local_line "$name" "$local_ver"
    else
      printf "  ${B_WHT}%-16s${NC} ${CYN}%s${NC}  ${YLW}(нет данных о последней)${NC}\n" "$name" "$local_ver"
    fi
    return 0
  fi

  if [ "$name" = "xkeen-ui" ]; then
    cmp=$(panel_python 'from services.module_update_channel import panel_update_available
print(-1 if panel_update_available(*sys.argv[1:]) else 0)' \
      "$local_ver" "$remote_ver" "$panel_channel" 2>/dev/null)
    if [ -z "$cmp" ]; then
      if [ "$records" = 1 ]; then
        printf 'version\t%s\t%s\t%s\tunknown\n' "$name" "$local_ver" "$remote_ver"
        return 0
      fi
      print_local_line "$name" "$local_ver"
      _out "  ${YLW}Сравнение версий панели недоступно.${NC}"
      return 0
    fi
  else
    cmp=$(compare_versions "$local_ver" "$remote_ver")
  fi

  if [ "$records" = 1 ]; then
    result=current
    if [ "$cmp" -lt 0 ] 2>/dev/null; then result=update; fi
    printf 'version\t%s\t%s\t%s\t%s\n' "$name" "$local_ver" "$remote_ver" "$result"
  elif [ "$cmp" -lt 0 ] 2>/dev/null; then
    printf "  ${B_WHT}%-16s${NC} ${CYN}%s${NC}  ->  ${B_GRN}%s${NC}  ${B_YLW}обновление доступно${NC}\n" \
      "$name" "$local_ver" "$remote_ver"
  else
    printf "  ${B_WHT}%-16s${NC} ${B_GRN}%s${NC}  ${GRN}актуально${NC}\n" \
      "$name" "$local_ver"
  fi
}

show_core() {
  engine="$1"
  local_v="$2"
  repo="$3"
  profile_info=$(get_core_profile "$engine" "$local_v")
  profile=$(printf '%s\n' "$profile_info" | head -n 1)
  installed=$(printf '%s\n' "$profile_info" | sed -n '2p')
  remote_v=""
  if [ "$offline" = "1" ] || [ -z "$local_v" ]; then
    print_component "$engine" "$local_v" ""
  elif [ "$profile" = "official" ] && [ "${installed:-official}" = "official" ] && \
      [ "${local_v#alpha-}" = "$local_v" ]; then
    remote_v=$(get_github_latest "$repo")
    print_component "$engine" "$local_v" "$remote_v"
  elif [ "$records" = 1 ]; then
    printf 'version\t%s\t%s\t\tprofile\n' "$engine" "$local_v"
  else
    print_local_line "$engine" "$local_v"
    _out "  ${YLW}Сравнение недоступно для этого профиля.${NC}"
  fi
  if [ "$records" = 1 ]; then
    printf 'profile\t%s\t%s\n' "$engine" "${installed:-$profile}"
    return 0
  fi
  print_local_line "Профиль" "${profile:-не определён}"
  if [ -n "$installed" ] && [ "$installed" != "$profile" ]; then
    print_local_line "Установлен" "$installed"
  fi
}

normalize_component() {
  value=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')

  case "$value" in
    ""|all)
      printf '%s' ""
      ;;
    ui|panel|panel-ui|xkeen_ui|xkeenui)
      printf '%s' "xkeen-ui"
      ;;
    packages|package|pkg|pkgs|opkg)
      printf '%s' "entware"
      ;;
    xkeen|xkeen-ui|xray|mihomo|system|entware)
      printf '%s' "$value"
      ;;
    *)
      printf '%s' "$value"
      ;;
  esac
}

want_component() {
  selected="$1"
  target="$2"

  [ -z "$selected" ] && return 0
  [ "$selected" = "$target" ] && return 0
  return 1
}

needs_remote_versions() {
  selected="$1"

  case "$selected" in
    ""|xkeen|xkeen-ui|xray|mihomo)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

show_versions_section() {
  offline="$1"
  selected="$2"

  show_versions=0
  for item in system xkeen xkeen-ui xray mihomo; do
    if want_component "$selected" "$item"; then
      show_versions=1
      break
    fi
  done

  [ "$show_versions" = "1" ] || return 0

  if [ "$records" = 0 ]; then
    section_header "ВЕРСИИ КОМПОНЕНТОВ" "$B_CYN"
    _out ""
  fi

  if want_component "$selected" "system"; then
    fw=$(get_firmware_version)
    kern=$(get_kernel_version)
    print_local_line "Прошивка" "$fw"
    print_local_line "Ядро" "$kern"

    if [ -n "$fw" ] || [ -n "$kern" ]; then
      _out ""
    fi
  fi

  if want_component "$selected" "xkeen"; then
    local_v=$(get_local_xkeen_version)
    remote_v=""
    beta_v=""
    if [ "$offline" != "1" ]; then
      remote_v=$(get_github_latest "jameszeroX/XKeen")
      beta_v=$(get_xkeen_beta_version "jameszeroX/XKeen")
    fi
    # Если бета новее локальной — показываем стрелку на бету
    # Иначе сравниваем со стабильным релизом
    show_v="$remote_v"
    if [ -n "$beta_v" ] && [ -n "$local_v" ]; then
      beta_num=$(extract_version "$beta_v")
      local_num=$(extract_version "$local_v")
      if [ -n "$beta_num" ] && [ -n "$local_num" ]; then
        cmp=$(compare_versions "$local_num" "$beta_num")
        if [ "$cmp" -lt 0 ] 2>/dev/null; then
          show_v="$beta_v"
        fi
      fi
    fi
    print_component "xkeen" "$local_v" "$show_v"
  fi

  if want_component "$selected" "xkeen-ui"; then
    local_v=$(get_local_xkeen_ui_version)
    remote_v=""
    panel_channel=$(get_panel_channel)
    panel_repo=$(get_local_xkeen_ui_repo)
    if [ "$offline" != "1" ] && [ -n "$local_v" ] && [ -n "$panel_repo" ]; then
      case "$panel_channel" in
        prerelease) remote_v=$(get_github_latest "$panel_repo" prerelease) ;;
        stable) remote_v=$(get_github_latest "$panel_repo" panel_stable) ;;
      esac
    fi
    print_component "xkeen-ui" "$local_v" "$remote_v"
    print_local_line "Канал" "$panel_channel"
  fi

  if want_component "$selected" "xray"; then
    show_core xray "$(get_local_xray_version)" "${XKEEN_UI_XRAY_REPO:-XTLS/Xray-core}"
  fi

  if want_component "$selected" "mihomo"; then
    show_core mihomo "$(get_local_mihomo_version)" "${XKEEN_UI_MIHOMO_REPO:-MetaCubeX/mihomo}"
  fi

  if [ "$offline" != "1" ] && [ "$records" = 0 ]; then
    _out ""
    _out "  ${CYN}Кэш версий: ${CACHE_DIR} (TTL: $((CACHE_TTL / 3600))ч)${NC}"
  fi
}

show_entware_section() {
  selected="$1"

  if ! want_component "$selected" "entware"; then
    return 0
  fi

  section_header "ПАКЕТЫ ENTWARE" "$B_BLU"

  if ! has_cmd opkg; then
    _out "  ${YLW}opkg не найден — Entware не установлен или недоступен.${NC}"
    return 0
  fi

  count=$(get_entware_package_count)
  [ -n "$count" ] || count="0"
  printf "  ${B_WHT}%-16s${NC} ${CYN}%s${NC}\n" "Установлено" "$count"
  [ "$selected" = "entware" ] || return 0

  packages=$(get_entware_packages)
  if [ -z "$packages" ]; then
    _out ""
    _out "  ${YLW}Список пакетов пуст или недоступен.${NC}"
    return 0
  fi

  _out ""
  printf '%s\n' "$packages" | while IFS="$(printf '\t')" read -r name version; do
    [ -n "$name" ] || continue
    printf "  ${B_WHT}%-24s${NC} ${CYN}%s${NC}\n" "$name" "$version"
  done
}

check_all() {
  offline="$1"
  selected="$2"

  show_versions_section "$offline" "$selected"
  show_entware_section "$selected"
  _out ""
}

main() {
  offline=0
  selected=""
  records=0

  while [ $# -gt 0 ]; do
    case "$1" in
      --records)
        records=1
        ;;
      --offline|-o)
        offline=1
        ;;
      --component|-c)
        selected="$2"
        shift
        ;;
      --clear-cache)
        clear_cache || return 1
        _out "${GRN}Кэш очищен${NC}"
        return 0
        ;;
      --help|-h)
        _out "Использование: version_check.sh [опции]"
        _out "  Без аргументов            Проверить версии и число пакетов Entware"
        _out "  --offline, -o             Без обращения к GitHub"
        _out "  --component, -c ИМЯ       Один компонент: xkeen, xkeen-ui, xray, mihomo, system, entware"
        _out "  --clear-cache             Очистить кэш версий"
        _out "  --help, -h                Эта справка"
        return 0
        ;;
      *)
        ;;
    esac
    shift
  done

  selected=$(normalize_component "$selected")

  case "$selected" in
    ""|xkeen|xkeen-ui|xray|mihomo|system|entware)
      ;;
    *)
      _out "${B_RED}Неизвестный компонент: ${selected}${NC}"
      _out "Доступно: xkeen, xkeen-ui, xray, mihomo, system, entware"
      return 1
      ;;
  esac

  if [ "$offline" != "1" ] && needs_remote_versions "$selected" && ! has_cmd curl && ! has_cmd wget; then
    _out "${YLW}Внимание: curl и wget не найдены — онлайн-проверка недоступна.${NC}"
    offline=1
  fi

  if [ "$records" = 1 ]; then
    if [ "$selected" = entware ]; then
      has_cmd opkg || return 1
      get_entware_packages
    else
      show_versions_section "$offline" "$selected"
    fi
    return
  fi
  check_all "$offline" "$selected"
}

main "$@"
