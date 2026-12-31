#!/bin/sh
# device-locks — процессы, удерживающие устройство или его точки монтирования.
. "$(dirname "$0")/storage_inventory.sh"

records=0
if [ "${1:-}" = --records ]; then
  records=1
  shift
fi

unavailable() {
  printf 'Проверка недоступна: %s\n' "$1" >&2
  exit 1
}

show_pid() {
  case " $pids " in *" $1 "*) return ;; esac
  pids="$pids $1"
  name=$(tr -d '[:cntrl:]' 2>/dev/null < "$proc_root/$1/comm") || name=?
  if [ "$records" = 1 ]; then
    printf 'holder\t%s\t%s\n' "$1" "${name:-?}"
  else
    printf '  PID %-7s %s\n' "$1" "${name:-?}"
  fi
}

# fuser может вернуть PID с буквенным суффиксом. Не выводим диагностические
# строки и не читаем cmdline, где могут оказаться пароли и токены.
scan_fuser() {
  result=$(fuser "$@" 2>/dev/null) || return 1
  ids=$(printf '%s\n' "$result" | awk '{
    for (i=1; i<=NF; i++) if ($i ~ /^[0-9]+[a-z]*$/) {
      sub(/[a-z]+$/, "", $i)
      print $i
    }
  }')
  [ -n "$ids" ] || return 1
  for pid in $ids; do
    show_pid "$pid"
  done
  checked=1
}

# Один обход /proc для всех разделов. Передаём awk только цели ссылок,
# сохраняем в памяти только найденные пары устройство/PID и статус.
proc_links() {
  while read -r device blocks fs swap uuid label; do
    printf 'device %s\n' "$device"
    storage_mounts "$device" "$uuid" || printf 'partial\n'
  done <<EOF
$inventory
EOF
  # Старые версии readlink принимают только один аргумент.
  batch=$(readlink /proc/self /proc/self 2>/dev/null | awk 'END {print NR}')
  for process in "$proc_root"/[0-9]*; do
    [ -d "$process" ] || continue
    if [ ! -r "$process/fd" ] || [ ! -x "$process/fd" ]; then
      [ ! -d "$process" ] || printf 'partial\n'
      continue
    fi
    printf 'pid %s\n' "${process##*/}"
    set -- "$process"/fd/*
    [ "$1" != "$process/fd/*" ] || set --
    [ ! -L "$process/cwd" ] || set -- "$process/cwd" "$@"
    [ "$#" -gt 0 ] || continue
    if [ "$batch" = 2 ] && readlink "$@" 2>/dev/null; then continue; fi
    for link do
      # A descriptor can close between glob expansion and readlink.
      readlink "$link" 2>/dev/null || [ ! -L "$link" ] || printf 'partial\n'
    done
  done
}

scan_proc() {
  command -v readlink >/dev/null 2>&1 || return 1
  [ -r "$proc_root" ] && [ -x "$proc_root" ] || return 1
  if [ -z "$proc_results" ]; then
    proc_results=$(proc_links | awk '
      /^device / { device=$2; devices[device]=1; next }
      /^pid [0-9]+$/ { pid=$2; next }
      /^partial$/ { partial=1; next }
      !pid { mounts[$0]=device; next }
      {
        checked=1
        sub(/ \(deleted\)$/, "")
        if ($0 in devices && !found[$0, pid]++) print $0, pid
        for (path in mounts)
          if (($0 == path || index($0, path "/") == 1) && !found[mounts[path], pid]++)
            print mounts[path], pid
      }
      END {
        print "status", checked+0, partial+0
      }') || return 1
  fi
  while read -r device pid incomplete; do
    if [ "$device" = status ]; then
      [ "$pid" = 0 ] || checked=1
      [ "$incomplete" = 0 ] || partial=1
    elif [ "$device" = "$dev" ] && [ -d "$proc_root/$pid" ]; then
      show_pid "$pid"
    fi
  done <<EOF
$proc_results
EOF
  [ "$checked" = 1 ]
}

check_device() {
  if [ "$records" = 0 ]; then
    printf '\n%s (%s)\n' "${dev##*/}" "$(printf '%s\n' "$paths" | awk 'NR > 1 {printf ", "} {printf "%s", $0}')"
  fi
  pids=
  partial=0
  checked=0
  fallback=0
  if command -v fuser >/dev/null 2>&1; then
    has_fuser=1
    if [ -e "$dev" ]; then
      scan_fuser "$dev" || fallback=1
    fi
  else
    fallback=1
    has_fuser=0
  fi
  while IFS= read -r mount; do
    [ -n "$mount" ] || continue
    if [ ! -d "$mount" ]; then
      partial=1
    elif [ "$has_fuser" = 1 ]; then
      scan_fuser -m "$mount" || fallback=1
    fi
  done <<EOF
$paths
EOF
  if [ -z "$paths" ] && [ ! -e "$dev" ] && [ "$swap" = 0 ]; then
    printf '  Проверка недоступна: устройство отсутствует\n' >&2
    return 1
  fi
  if [ "$fallback" = 1 ]; then
    scan_proc || partial=1
  fi
  if [ "$records" = 1 ]; then
    [ "$checked" = 1 ] || [ "$swap" = 1 ] || return 1
    printf 'status\t%s\t%s\n' "$swap" "$partial"
    return 0
  fi
  if [ "$swap" = 1 ]; then
    printf '  Активный swap\n'
  fi
  if [ -n "$pids" ] || [ "$swap" = 1 ]; then
    printf '  Занято\n'
  elif [ "$checked" = 0 ]; then
    printf '  Проверка недоступна: нет доступа к процессам\n' >&2
    return 1
  elif [ "$partial" = 0 ]; then
    printf '  Ничего не обнаружено\n'
  fi
  if [ "$partial" = 1 ]; then
    printf '  Проверено частично\n'
  fi
  return 0
}

case "${1:-}" in
  --help|-h)
    printf '%s\n' 'device-locks [устройство | --mountpoint путь | --choose]' \
      '  Без аргументов    Проверить все смонтированные устройства и активный swap' \
      '  /dev/sda1         Проверить конкретное устройство' \
      '  -m /opt           Проверить раздел по точке монтирования' \
      '  --choose          Выбрать раздел из списка'
    exit 0 ;;
  --mountpoint|-m)
    [ "$#" = 2 ] && [ -d "$2" ] || unavailable 'укажите существующую точку монтирования'
    wanted=$(readlink -f "$2" 2>/dev/null) || unavailable 'не удалось определить путь'
    ;;
  UUID=*)
    [ "$records" = 1 ] && [ "$#" = 1 ] || unavailable 'используйте device-locks --help'
    mode=$1 ;;
  /dev/*|--choose|'')
    [ "$#" -le 1 ] || unavailable 'используйте device-locks --help'
    mode=${1:-} ;;
  *) unavailable 'используйте device-locks --help' ;;
esac

inventory=$(storage_inventory) || unavailable 'нет данных о монтировании'
[ -n "$inventory" ] || unavailable 'устройства не найдены'
if [ "$mode" = --choose ]; then
  printf 'Выберите раздел для проверки\n'
  number=0
  while read -r dev blocks fs swap uuid label; do
    number=$((number+1))
    printf '  %s. %s %s\n' "$number" "$dev" "$label"
    storage_mounts "$dev" "$uuid" | sed 's/^/     /'
    [ "$swap" = 0 ] || printf '     Активный swap\n'
  done <<EOF
$inventory
EOF
  printf 'Номер раздела (0 — выход): '
  read -r selected || exit 1
  [ "$selected" != 0 ] || exit 0
  case "$selected" in ''|*[!0-9]*) unavailable 'неверный номер раздела' ;; esac
  mode=$(printf '%s\n' "$inventory" | awk -v n="$selected" 'NR == n {print $1}')
  [ -n "$mode" ] || unavailable 'неверный номер раздела'
fi

found=0
status=0
proc_results=
while read -r dev blocks fs swap uuid label; do
  paths=$(storage_mounts "$dev" "$uuid") || unavailable 'нет данных о монтировании'
  if [ -n "$wanted" ]; then
    match=0
    while IFS= read -r mount; do
      [ -n "$mount" ] || continue
      if [ "$mount" = "$wanted" ] || [ "$(readlink -f "$mount" 2>/dev/null)" = "$wanted" ]; then
        match=1
        break
      fi
    done <<EOF
$paths
EOF
    [ "$match" = 1 ] || continue
  elif [ -n "$mode" ]; then
    [ "$dev" = "$mode" ] || continue
  elif [ -z "$paths" ] && [ "$swap" = 0 ]; then
    continue
  fi
  found=1
  check_device || status=1
done <<EOF
$inventory
EOF
[ "$found" = 1 ] || unavailable 'устройство или точка монтирования не найдены'
exit "$status"
