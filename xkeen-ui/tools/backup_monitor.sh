#!/bin/sh
# backup_monitor.sh - monitor backup artifacts and inspect existing items.

NC='\033[0m'
RED='\033[0;31m'
YLW='\033[0;33m'
B_RED='\033[1;31m'
B_GRN='\033[1;32m'
B_YLW='\033[1;33m'
B_CYN='\033[1;36m'

STATE_DIR="${XKEEN_UI_STATE_DIR:-/opt/var/lib/xkeen-ui}"
STATE_FILE="$STATE_DIR/backup.state"
SCAN_ROOTS_OVERRIDE="${XKEEN_BACKUP_MONITOR_PATHS:-}"
LOCAL_BACKUP_DIR="${XKEEN_LOCAL_BACKUP_DIR:-/opt/backups}"
XRAY_BACKUP_DIR="${XKEEN_XRAY_BACKUP_DIR:-/opt/etc/xray/configs/backups}"
MIHOMO_ROOT_DIR="${MIHOMO_ROOT:-/opt/etc/mihomo}"
MIHOMO_BACKUP_DIR="${XKEEN_MIHOMO_BACKUP_DIR:-$MIHOMO_ROOT_DIR/backup}"

umask 077
CR=$(printf '\r')

_out() { printf '%b\n' "$*"; }
has_cmd() { command -v "$1" >/dev/null 2>&1; }

format_size() {
  bytes="$1"
  if [ "$bytes" -ge 1073741824 ] 2>/dev/null; then
    awk -v b="$bytes" 'BEGIN{printf "%.2f ГБ", b/1073741824}'
  elif [ "$bytes" -ge 1048576 ] 2>/dev/null; then
    awk -v b="$bytes" 'BEGIN{printf "%.2f МБ", b/1048576}'
  elif [ "$bytes" -ge 1024 ] 2>/dev/null; then
    awk -v b="$bytes" 'BEGIN{printf "%.1f КБ", b/1024}'
  else
    printf '%d Б' "${bytes:-0}"
  fi
}

format_speed() {
  bps="$1"
  if [ "$bps" -ge 1048576 ] 2>/dev/null; then
    awk -v b="$bps" 'BEGIN{printf "%.2f МБ/с", b/1048576}'
  elif [ "$bps" -ge 1024 ] 2>/dev/null; then
    awk -v b="$bps" 'BEGIN{printf "%.1f КБ/с", b/1024}'
  else
    printf '%d Б/с' "${bps:-0}"
  fi
}

format_time() {
  secs="$1"
  if [ "$secs" -ge 3600 ] 2>/dev/null; then
    h=$((secs / 3600))
    m=$(((secs % 3600) / 60))
    s=$((secs % 60))
    printf '%dч %02dм %02dс' "$h" "$m" "$s"
  elif [ "$secs" -ge 60 ] 2>/dev/null; then
    m=$((secs / 60))
    s=$((secs % 60))
    printf '%dм %02dс' "$m" "$s"
  else
    printf '%dс' "${secs:-0}"
  fi
}

spinner_frame() {
  case $(( $1 % 4 )) in
    0) printf '|' ;;
    1) printf '/' ;;
    2) printf '-' ;;
    3) printf '\\' ;;
  esac
}

sleep_brief() {
  sleep 0.2 2>/dev/null || sleep 1
}

clear_progress_line() {
  printf '\r\033[K' >&2 2>/dev/null || true
}

# BusyBox on Keenetic may lack stat -c. Never read a whole archive for its size.
get_file_size() {
  size=$(LC_ALL=C ls -ldn "$1" 2>/dev/null | awk 'NR==1 {print $5}')
  printf '%s' "${size:-0}"
}

get_file_mtime_epoch() {
  date -r "$1" +%s 2>/dev/null || echo 0
}

get_file_mtime_text() {
  date -r "$1" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo '?'
}

get_backup_kind() {
  path="$1"
  name=$(basename "$path" 2>/dev/null)
  lower=$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')

  if [ -d "$path" ]; then
    case "$lower" in
      *configs*xray*) printf 'xray-config-dir' ;;
      *configs*mihomo*) printf 'mihomo-config-dir' ;;
      *) printf 'backup-dir' ;;
    esac
    return 0
  fi

  case "$lower" in
    *.tar.gz)
      case "$lower" in
        *entware*backup*) printf 'entware-archive' ;;
        *) printf 'archive' ;;
      esac
      ;;
    *.json|*.jsonc)
      printf 'xray-config-file'
      ;;
    *.yaml|*.yml)
      printf 'mihomo-config-file'
      ;;
    *)
      printf ''
      ;;
  esac
}

backup_kind_label() {
  case "$1" in
    entware-archive) printf 'Entware архив' ;;
    archive) printf 'Архив' ;;
    xray-config-dir) printf 'Xray конфиг-бэкап' ;;
    mihomo-config-dir) printf 'Mihomo конфиг-бэкап' ;;
    backup-dir) printf 'Каталог бэкапа' ;;
    xray-config-file) printf 'Xray snapshot' ;;
    mihomo-config-file) printf 'Mihomo backup' ;;
    *) printf 'Бэкап' ;;
  esac
}

# This is a data file, including paths supplied by the user. Never source it.
read_state() {
  state="" state_path="" timestamp="" current_size="" elapsed="" speed_bps="" writer_pid=""
  [ -r "$STATE_FILE" ] || return 1
  while IFS='=' read -r key value; do
    value=${value%"$CR"}
    case "$key" in
      file) state_path=$value; continue ;;
      state) state=$value; continue ;;
    esac
    case "$value" in ''|*[!0-9]*|0?*) continue ;; esac
    case "$key" in
      timestamp) timestamp=$value ;;
      current_size) current_size=$value ;;
      elapsed) elapsed=$value ;;
      speed_bps) speed_bps=$value ;;
      pid) writer_pid=$value ;;
    esac
  done < "$STATE_FILE"
  case "$state" in
    running)
      if [ -n "$writer_pid" ] && ! kill -0 "$writer_pid" 2>/dev/null; then state=interrupted; fi
      ;;
    done|failed|interrupted|timeout) ;;
    *) return 1 ;;
  esac
}

collect_scan_roots() {
  explicit_dir="$1"

  if [ -n "$explicit_dir" ] && [ -d "$explicit_dir" ]; then
    printf '%s\n' "$explicit_dir"
    return 0
  fi

  if [ -n "$SCAN_ROOTS_OVERRIDE" ]; then
    printf '%s\n' "$SCAN_ROOTS_OVERRIDE" | tr ':;' '\n' | awk 'NF && !seen[$0]++ { print $0 }'
    return 0
  fi

  {
    awk '$1 ~ /^\/dev\/(sd|mmcblk|nvme)/ {gsub(/\\040/, " ", $2); print $2}' /proc/mounts 2>/dev/null |
      while IFS= read -r mount; do
        # /opt is also visible at /tmp/mnt/<UUID> on Keenetic.
        [ "$mount" -ef /opt ] || printf '%s\n' "$mount"
      done
    [ -d /storage ] && printf '/storage\n'
    [ -d /opt ] && printf '/opt\n'
    [ -d /tmp ] && printf '/tmp\n'
    [ -d "$LOCAL_BACKUP_DIR" ] && printf '%s\n' "$LOCAL_BACKUP_DIR"
    [ -d "$XRAY_BACKUP_DIR" ] && printf '%s\n' "$XRAY_BACKUP_DIR"
    [ -d "$MIHOMO_BACKUP_DIR" ] && printf '%s\n' "$MIHOMO_BACKUP_DIR"
  } | awk 'NF && !seen[$0]++ { print $0 }'
}

append_backup_entry() {
  path=$1
  case "$path" in *"$(printf '\t')"*|*'
'*) return 0 ;; esac
  [ -e "$path" ] || return 0

  kind=$(get_backup_kind "$path")
  [ -n "$kind" ] || return 0

  printf '%s\t%s\t%s\n' "$(get_file_mtime_epoch "$path")" "$kind" "$path"
}

scan_backup_dir() {
  dir="$1"
  [ -d "$dir" ] || return 0

  # In a Keenetic bundle only the main archive is a complete backup.
  for f in "$dir"/*entware*backup*.tar.gz "$dir"/*_entware_backup_*_keenetic/*_keenetic.tar.gz; do
    append_backup_entry "$f"
  done

  for f in "$dir"/*configs*xray* "$dir"/*configs*mihomo*; do
    append_backup_entry "$f"
  done

  case "$dir" in
    "$XRAY_BACKUP_DIR")
      for f in "$dir"/*.json "$dir"/*.jsonc; do
        append_backup_entry "$f"
      done
      ;;
    "$MIHOMO_BACKUP_DIR")
      for f in "$dir"/*.yaml "$dir"/*.yml; do
        append_backup_entry "$f"
      done
      ;;
  esac
}

scan_backup_index() {
  collect_scan_roots "$1" | while IFS= read -r root; do
    [ -n "$root" ] || continue
    scan_backup_dir "$root"
    scan_backup_dir "$root/backups"
    scan_backup_dir "$root/backup"
  done | sort -t "$(printf '\t')" -k1,1nr | awk -F '\t' '!seen[$3]++'
}

validate_archive_with_spinner() {
  file=$1
  tar -tzf "$file" >/dev/null 2>&1 &
  pid=$!
  spin=0

  while kill -0 "$pid" 2>/dev/null; do
    frame=$(spinner_frame "$spin")
    printf '\r\033[K  Проверяю архив %s' "$frame" >&2
    sleep_brief
    spin=$((spin + 1))
  done

  wait "$pid"
  rc=$?
  clear_progress_line
  return "$rc"
}

# Read the manifest as data. Do not extract files to disk, run the archived
# scripts, or pass untrusted paths from the manifest to sha256sum -c.
check_bundle() {
  payload=$1
  loader="$(dirname "$payload")/install/restore.tar.gz"
  if [ ! -f "$loader" ]; then
    _out "${YLW}Нет install/restore.tar.gz. Для ручной распаковки используйте основной архив.${NC}"
    return 1
  fi
  if ! has_cmd sha256sum; then
    _out "${YLW}Проверка комплекта недоступна без sha256sum.${NC}"
    return 1
  fi
  if ! entries=$(tar -tzf "$loader" 2>/dev/null) ||
     ! printf '%s\n' "$entries" | grep -Fxq './etc/init.d/rc.unslung' ||
     ! manifest=$(tar -xOzf "$loader" ./.xkeen-install/SHA256SUMS 2>/dev/null); then
    _out "${RED}Загрузчик повреждён или не содержит SHA256SUMS.${NC}"
    return 1
  fi
  for component in "$payload" .xkeen-install/rc.unslung .xkeen-install/exclude; do
    if [ "$component" = "$payload" ]; then
      expected_name=$(basename "$payload")
      sum=$(sha256sum < "$payload") || return 1
    else
      expected_name=$component
      if ! printf '%s\n' "$entries" | grep -Fxq "./$component"; then
        printf 'В загрузчике отсутствует %s\n' "$component" >&2
        return 1
      fi
      sum=$(tar -xOzf "$loader" "./$component" 2>/dev/null | sha256sum) || return 1
    fi
    # Match the entire record, including the archive name and binary marker.
    digest=${sum%% *}
    if ! printf '%s\n' "$manifest" | grep -Fxq -e "$digest  $expected_name" -e "$digest *$expected_name"; then
      printf '%b✗ Не совпадает имя или SHA-256 файла %s%b\n' "$RED" "$expected_name" "$NC"
      return 1
    fi
  done
  _out "${B_GRN}✓ Комплект Keenetic проверен. Имена и SHA-256 совпадают.${NC}"
}

check_item() {
  item=$1
  case "$item" in
    */install/restore.tar.gz|install/restore.tar.gz)
      _out "Выбран загрузчик. Укажите основной архив *_keenetic.tar.gz."
      return 1 ;;
  esac
  type=$(get_backup_kind "$item")
  printf '\n%b═══ Статус бэкапа ═══%b\n' "$B_CYN" "$NC"
  printf '  Найден бэкап · %s\n  %s\n' "$(backup_kind_label "$type")" "$item"
  case "$type" in
    entware-archive|archive)
      if ! has_cmd tar || [ ! -r "$item" ]; then
        _out "${YLW}Проверка архива недоступна${NC}"
        return 1
      fi
      if ! validate_archive_with_spinner "$item"; then
        _out "${B_RED}✗ архив повреждён${NC}"
        return 1
      fi
      _out "${B_GRN}✓ архив валиден${NC}"
      case "$item" in *_keenetic.tar.gz) check_bundle "$item" || return 1 ;; esac
      ;;
    *-dir)
      if [ ! -r "$item" ] || [ ! -x "$item" ]; then
        _out "${YLW}Проверка каталога недоступна${NC}"
        return 1
      fi
      if [ -z "$(ls -A "$item" 2>/dev/null)" ]; then
        _out "${YLW}Каталог пуст${NC}"
        return 1
      fi
      _out "  каталог доступен, содержимое не проверялось"
      ;;
    *-file)
      if [ ! -s "$item" ]; then
        _out "${YLW}Файл пуст${NC}"
        return 1
      fi
      _out "  Файл найден, содержимое не проверялось"
      ;;
    *) _out "${YLW}Тип копии не поддерживается${NC}"; return 1 ;;
  esac
}

print_state_status() {
  _out "${B_CYN}═══ Последняя операция Entware ═══${NC}"
  case "$state" in
    running)
      _out "  Статус:     ${B_YLW}● В процессе${NC}"
      ;;
    done)
      if [ -f "$state_path" ]; then
        _out "  Создание завершено. Целостность проверяется отдельно."
      else
        _out "  ${YLW}Копия создана ранее, сейчас файл недоступен${NC}"
      fi
      ;;
    failed) _out "  ${B_RED}● Ошибка создания бэкапа${NC}" ;;
    interrupted)
      _out "  Статус:     ${B_RED}● Прерван${NC}"
      ;;
    timeout)
      _out "  Статус:     ${B_RED}● Таймаут${NC}"
      ;;
    *)
      _out "  Статус:     ${YLW}● Неизвестен ($state)${NC}"
      ;;
  esac

  [ -z "$state_path" ] || printf '  Путь: %s\n' "$state_path"
  [ -n "$current_size" ] && [ "$current_size" -gt 0 ] 2>/dev/null && \
    _out "  Размер:     $(format_size "$current_size")"
  [ -n "$speed_bps" ] && [ "$speed_bps" -gt 0 ] 2>/dev/null && \
    _out "  Скорость:   $(format_speed "$speed_bps")"
  [ -n "$elapsed" ] && [ "$elapsed" -gt 0 ] 2>/dev/null && \
    _out "  Время:      $(format_time "$elapsed")"

  if [ -n "$timestamp" ]; then
    now=$(date +%s 2>/dev/null)
    ago=$((now - timestamp))
    [ "$ago" -lt 0 ] && ago=0
    _out "  Обновлено:  $(format_time "$ago") назад"
  fi
}

# Legacy positional form: observe the producer, never infer success from a
# pause in writes, and never replace the producer's state from the observer.
monitor_backup() {
  dir=${1%/}
  dir=$(cd "${dir:-/}" && pwd -P) || return 1
  pattern=${2:-*_entware_backup_*.tar.gz}
  interval=${3:-2}
  case "$interval" in ''|0*|*[!0-9]*) return 1 ;; esac
  started=$(date +%s)
  watched=""
  _out "Ожидаю начало бэкапа. Ctrl+C завершает только наблюдение."
  while :; do
    if read_state; then
      case "$state_path" in
        "$dir"/*)
          name=${state_path##*/}
          case "${name%.part}" in
            $pattern)
              if [ "$state" = running ]; then
                watched=$writer_pid
                printf '\r\033[K  Запись · %s' "$(format_size "$(get_file_size "$state_path" 2>/dev/null)")"
              elif { [ -n "$watched" ] && [ "$writer_pid" = "$watched" ]; } ||
                   [ "${timestamp:-0}" -gt "$started" ]; then
                printf '\n'
                print_state_status
                [ "$state" = done ] && [ -f "$state_path" ]
                return $?
              fi
              ;;
          esac
          ;;
      esac
    fi
    if [ -z "$watched" ] && [ "$(($(date +%s) - started))" -ge 300 ]; then
      _out "За 5 минут не получено подтверждение начала бэкапа."
      return 1
    fi
    sleep "$interval"
  done
}

# History is metadata only. Explicit verification reads just the chosen item.
list_backups() {
  count=0
  while IFS="$(printf '\t')" read -r epoch kind path; do
    count=$((count + 1))
    info=$(backup_kind_label "$kind")
    if [ -f "$path" ]; then info="$info · $(format_size "$(get_file_size "$path")")"; fi
    printf '%d. %s · %s\n   %s\n' "$count" "$info" "$(get_file_mtime_text "$path")" "$path"
  done < "$index_file"
  if [ "$count" = 0 ]; then
    _out "Бэкапы не найдены"
  else
    printf 'Всего: %s бэкап(ов) · без проверки содержимого\n' "$count"
  fi
}

inspect_backups() {
  mode=$1
  target=$2
  if [ "$mode" = --verify ] && [ -f "$target" ]; then
    check_item "$target"
    return $?
  fi
  if [ -n "$target" ] && [ ! -d "$target" ]; then
    printf 'Путь не найден: %s\n' "$target" >&2
    return 1
  fi
  index_file=$(mktemp /tmp/xk_backup_monitor.XXXXXX) || return 1
  trap 'rm -f "$index_file"' EXIT
  scan_backup_index "$target" > "$index_file" || return 1
  if [ "$mode" != --status ]; then list_backups; fi
  case "$mode" in
    --list) return 0 ;;
    --verify)
      [ "$count" -gt 0 ] || return 1
      printf 'Номер копии для проверки (0 — выход): '
      read -r number || return 1
      number=${number%"$CR"}
      case "$number" in 0) return 0 ;; ''|*[!0-9]*) return 1 ;; esac
      [ "$number" -gt 0 ] && [ "$number" -le "$count" ] || return 1
      item=$(sed -n "${number}p" "$index_file" | cut -f3-)
      check_item "$item"
      ;;
    *)
      shown=0
      if read_state; then
        case "$state_path" in
          "${target%/}"/*) print_state_status; shown=1 ;;
        esac
      fi
      if [ "$mode" = --status ]; then
        if IFS="$(printf '\t')" read -r epoch kind path < "$index_file"; then
          check_item "$path"
        elif [ "$shown" = 0 ]; then
          _out "Нет данных о бэкапе"
        fi
      else
        _out "Проверка выбранной копии: backup-monitor --verify"
        _out "Для установки комплекта Keenetic скопируйте основной архив и папку install в корень пустого раздела EXT4."
        _out "Ручная распаковка: entware-backup --restore-to АРХИВ ПУСТОЙ_КАТАЛОГ"
      fi
      ;;
  esac
}

case "$1" in
  --status|-s) inspect_backups --status "$2" ;;
  --list|-l) inspect_backups --list "$2" ;;
  --verify|-v) inspect_backups --verify "$2" ;;
  --help|-h)
    _out "backup-monitor [--list | --status | --verify] [каталог]"
    _out "  --list     История без распаковки"
    _out "  --status   Последняя операция и проверка последней копии"
    _out "  --verify   Выбор копии по номеру или проверка указанного файла"
    _out "  каталог [шаблон] [интервал]   Наблюдать за entware-backup"
    ;;
  "") inspect_backups history "" ;;
  *) [ -d "$1" ] && monitor_backup "$@" ;;
esac
