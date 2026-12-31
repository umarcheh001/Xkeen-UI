#!/bin/sh
# storage-dashboard — обзор дисков, монтирования и swap без обхода процессов.
. "$(dirname "$0")/storage_inventory.sh"

print_device() {
  paths=$(storage_mounts "$dev" "$uuid") || return 1
  case "$dev" in
    /dev/sd*[0-9]|/dev/mmcblk*p[0-9]*|/dev/nvme*p[0-9]*) kind=Раздел ;;
    /dev/sd*|/dev/mmcblk*|/dev/nvme*) kind=Диск ;;
    *) kind=Устройство ;;
  esac
  printf '\n%s %s  ·  %s\n' "$kind" "$dev" "$fs"
  [ -z "$label" ] || printf '  Метка: %s\n' "$label"
  [ "$uuid" = - ] || printf '  UUID: %s\n' "$uuid"
  if [ "$blocks" -gt 0 ]; then
    awk -v kb="$blocks" 'BEGIN {printf "  Размер: %.2f ГБ\n", kb/1048576}'
  fi
  if [ -n "$paths" ]; then
    printf '  Смонтирован:\n'
    while IFS= read -r path; do
      printf '    %s\n' "$path"
    done <<EOF
$paths
EOF
    first_path=${paths%%
*}
    df -kP "$first_path" 2>/dev/null | awk '
      NR > 1 {
        # Имя устройства и точка монтирования могут содержать пробелы.
        for (i=5; i<NF; i++) {
          if ($i ~ /^[0-9]+%$/ && $(i-1) ~ /^-?[0-9]+$/ && $(i-2) ~ /^[0-9]+$/ && $(i-3) ~ /^[0-9]+$/) {
            printf "  Свободно: %.2f ГБ из %.2f ГБ  ·  занято %s\n", $(i-1)/1048576, $(i-3)/1048576, $i
            found=1
            exit
          }
        }
      }
      END { if (!found) print "  Свободное место: данные недоступны" }'
  elif [ "$swap" = 0 ]; then
    printf '  Не смонтирован\n'
  fi
  [ "$swap" = 0 ] || printf '  Активный swap\n'
}

inventory=$(storage_inventory) || {
  printf 'Сведения о накопителях недоступны\n' >&2
  exit 1
}
if [ "${1:-}" = --records ]; then
  # The panel uses the same inventory and mount aliases as the terminal.
  while read -r dev blocks fs swap uuid label; do
    [ -n "$dev" ] || continue
    printf 'device\t%s\t%s\t%s\t%s\t%s\n' "$dev" "$blocks" "$fs" "$swap" "$label"
    storage_mounts "$dev" "$uuid" | while IFS= read -r path; do
      printf 'mount\t%s\n' "$path"
    done
  done <<EOF
$inventory
EOF
  exit 0
fi
printf 'ХРАНИЛИЩЕ\n'
if [ -z "$inventory" ]; then
  printf 'Блочные устройства не найдены\n'
else
  while read -r dev blocks fs swap uuid label; do
    print_device || exit 1
  done <<EOF
$inventory
EOF
fi

printf '\nSwap:\n'
if [ -r "$swaps_file" ]; then
  awk 'NR > 1 {
    gsub(/\\040/, " ", $1)
    printf "  %s  %s  %.1f/%.1f МБ (%.0f%%)\n", $1, $2, $4/1024, $3/1024, ($3 ? $4*100/$3 : 0)
  }
  END { if (NR < 2) print "  Swap не настроен" }' "$swaps_file"
else
  printf '  Данные недоступны\n'
fi
