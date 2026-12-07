#!/bin/sh
# Приведение окружения панели: работа, которая должна быть сделана после любой
# смены версии и лежит вне каталога панели — команды в /opt/bin, шаблоны,
# поправки совместимости.
#
# Файл подключается через `.`, а не запускается: install.sh вызывает его
# функции между шагами своего экрана. Здесь нет ни вопросов, ни рисования —
# только работа и строки для журнала (stdout вызывающего). Так ту же работу
# сможет выполнять обновление из панели, у которого терминала нет вовсе.
#
# Пути берутся из переменных вызывающего; значения ниже — для запуска без них.

: "${UI_DIR:=/opt/etc/xkeen-ui}"
: "${PYTHON_BIN:=/opt/bin/python3}"
PROVISION_BIN_DIR="${XKEEN_UI_BIN_DIR:-/opt/bin}"

# --- Команды в /opt/bin -----------------------------------------------------
# Утилиты панели лежат в $UI_DIR/tools. Чтобы их можно было вызвать по имени из
# терминала, в /opt/bin кладётся короткая обёртка. Утилиты нет (её модуль не
# установлен) — нет и команды.

provision_command_wrapper() {
  _pw_command="$1"
  _pw_source="$UI_DIR/tools/$2"
  _pw_target="$PROVISION_BIN_DIR/$_pw_command"

  if [ ! -f "$_pw_source" ]; then
    echo "[*] $_pw_command: скрипт не найден в $_pw_source (пропуск)"
    return 0
  fi

  echo "[*] Устанавливаю $_pw_command в $_pw_target..."
  {
    printf '%s\n' '#!/bin/sh'
    printf 'SCRIPT="%s"\n' "$_pw_source"
    printf '%s\n' 'if [ ! -f "$SCRIPT" ]; then'
    printf '  echo "%s: script not found: $SCRIPT" >&2\n' "$_pw_command"
    printf '%s\n' '  exit 127'
    printf '%s\n' 'fi'
    printf '%s\n' 'exec sh "$SCRIPT" "$@"'
  } > "$_pw_target"
  chmod +x "$_pw_target" 2>/dev/null || true
  chmod +x "$_pw_source" 2>/dev/null || true
}

provision_command_wrappers() {
  provision_command_wrapper sysmon sysmon_keenetic.sh
  provision_command_wrapper entware-backup entware_backup.sh
  provision_command_wrapper storage-dashboard storage_dashboard.sh

  # io-monitor из панели убран: снимаем и команду, и её скрипт.
  if [ -f "$PROVISION_BIN_DIR/io-monitor" ] || [ -f "$UI_DIR/tools/io_monitor.sh" ]; then
    echo "[*] Удаляю legacy io-monitor..."
    rm -f "$PROVISION_BIN_DIR/io-monitor" "$UI_DIR/tools/io_monitor.sh" 2>/dev/null || true
  fi

  provision_command_wrapper device-locks device_lock_detector.sh
  provision_command_wrapper memory-check memory_check.sh
  provision_command_wrapper version-check version_check.sh
  provision_command_wrapper backup-monitor backup_monitor.sh
}

# --- Шаблоны ----------------------------------------------------------------

same_ignoring_cr() {
  # Локальный архив, собранный на Windows, везёт шаблоны с CRLF, релизный — с LF.
  # Такая разница — не правка пользователя, и копия под неё не нужна.
  [ -f "$1" ] && [ -f "$2" ] || return 1
  [ "$(tr -d '\r' < "$1" | md5sum | cut -d' ' -f1)" = "$(tr -d '\r' < "$2" | md5sum | cut -d' ' -f1)" ]
}

template_body_md5() {
  tr -d '\r' < "$1" | md5sum | cut -d' ' -f1
}

template_shipped_md5() {
  # Что установщик положил под этим именем в прошлый раз ($1 — каталог, $2 — имя).
  [ -f "$1/.xkeen_shipped" ] || return 0
  awk -v name="$2" '$2 == name { print $1; exit }' "$1/.xkeen_shipped" 2>/dev/null || true
}

prune_template_copies() {
  # Копии .dist-* нужны только ради правок владельца. Одинаковые копии (в том
  # числе CRLF и LF одной сборки) и копии, равные нынешнему шаблону, правок не
  # хранят; из остальных остаются три последние.
  _pt_dir="$1"
  _pt_base="$2"
  _pt_current="$(template_body_md5 "$_pt_dir/$_pt_base" 2>/dev/null || true)"
  ls -1 "$_pt_dir" 2>/dev/null | sort -r | {
    _pt_seen=" "
    _pt_kept=0
    while IFS= read -r _pt_name; do
      case "$_pt_name" in
        "$_pt_base".dist-*) ;;
        *) continue ;;
      esac
      _pt_path="$_pt_dir/$_pt_name"
      [ -f "$_pt_path" ] || continue
      _pt_sum="$(template_body_md5 "$_pt_path")"
      case "$_pt_seen" in
        *" $_pt_sum "*) rm -f "$_pt_path"; continue ;;
      esac
      _pt_seen="$_pt_seen$_pt_sum "
      if [ "$_pt_sum" = "$_pt_current" ] || [ "$_pt_kept" -ge 3 ]; then
        rm -f "$_pt_path"
        continue
      fi
      _pt_kept=$((_pt_kept + 1))
    done
  }
}

sync_bundled_template_dir() {
  src_dir="$1"
  dest_dir="$2"
  label="$3"

  if [ ! -d "$src_dir" ]; then
    echo "[*] Шаблоны $label не найдены в архиве (пропуск)"
    return 0
  fi

  echo "[*] Устанавливаю шаблоны $label в $dest_dir..."
  mkdir -p "$dest_dir"

  if command -v date >/dev/null 2>&1; then
    TS="$(date +%Y%m%d-%H%M%S 2>/dev/null || date 2>/dev/null || echo "no-date")"
  else
    TS="no-date"
  fi

  # Хэши положенных шаблонов: шаблон, который владелец не открывал, при смене
  # версии заменяется без копии.
  shipped_new="$dest_dir/.xkeen_shipped.new"
  : > "$shipped_new" 2>/dev/null || shipped_new=""

  for f in "$src_dir"/*.json "$src_dir"/*.jsonc; do
    [ -f "$f" ] || continue
    base="$(basename "$f")"
    dest="$dest_dir/$base"

    if [ -f "$dest" ] && cmp -s "$f" "$dest" 2>/dev/null; then
      :
    elif same_ignoring_cr "$f" "$dest"; then
      cp -f "$f" "$dest"
    elif [ -f "$dest" ]; then
      shipped_sum="$(template_shipped_md5 "$dest_dir" "$base")"
      if [ -n "$shipped_sum" ] && [ "$shipped_sum" = "$(template_body_md5 "$dest")" ]; then
        echo "[*] ~ обновляю built-in шаблон $base"
      else
        cp -f "$dest" "$dest.dist-$TS" 2>/dev/null || true
        echo "[*] ~ обновляю built-in шаблон $base (backup: $base.dist-$TS)"
      fi
      cp -f "$f" "$dest"
    else
      echo "[*] + $base"
      cp -f "$f" "$dest"
    fi

    prune_template_copies "$dest_dir" "$base" || true
    [ -n "$shipped_new" ] && echo "$(template_body_md5 "$f") $base" >> "$shipped_new"
  done

  [ -n "$shipped_new" ] && mv -f "$shipped_new" "$dest_dir/.xkeen_shipped" 2>/dev/null || true
}

cleanup_legacy_xray_templates() {
  # Некоторые версии xkeen/xray могут подхватывать *.jsonc из /opt/etc/xray (recursive scan)
  # и из-за этого зависать/не стартовать. Начиная с этого релиза шаблоны живут в $UI_DIR/templates/*.
  # Поэтому аккуратно убираем ТОЛЬКО наши встроенные шаблоны из /opt/etc/xray/templates/*.

  LEGACY_ROOT="${1:-/opt/etc/xray/templates}"
  [ -d "$LEGACY_ROOT" ] || return 0

  # remove built-in routing templates by name
  for f in \
    "$LEGACY_ROOT/routing/05_routing_base.jsonc" \
    "$LEGACY_ROOT/routing/05_routing_zkeen_only.jsonc" \
    "$LEGACY_ROOT/routing/05_routing_all_proxy_except_ru.jsonc" \
    "$LEGACY_ROOT/routing/.xkeen_seeded" \
    "$LEGACY_ROOT/observatory/07_observatory_base.jsonc" \
    "$LEGACY_ROOT/observatory/.xkeen_seeded" \
    ; do
    [ -f "$f" ] && rm -f "$f" 2>/dev/null || true
  done

  # Try to prune empty dirs (best-effort)
  rmdir "$LEGACY_ROOT/routing" 2>/dev/null || true
  rmdir "$LEGACY_ROOT/observatory" 2>/dev/null || true
  rmdir "$LEGACY_ROOT" 2>/dev/null || true
}

provision_drop_tree_bytecode() {
  # Версии до 2.9 писали байткод в __pycache__ прямо в каталоге панели. Теперь
  # панель держит его в PYTHONPYCACHEPREFIX и эти каталоги не читает: они только
  # занимают место на накопителе и раздувают копию перед обновлением.
  # $1 — каталог панели, $2 — каталог кэша байткода, которым панель пользуется.
  _pb_ui="${1%/}"
  _pb_cache="${2%/}"
  [ -n "$_pb_ui" ] && [ -d "$_pb_ui" ] || return 0
  # Без отдельного кэша или с кэшем внутри панели байткод в дереве живой.
  [ -n "$_pb_cache" ] || return 0
  case "$_pb_cache/" in
    "$_pb_ui"/*) return 0 ;;
  esac
  find "$_pb_ui" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
}

provision_drop_libs_bytecode() {
  # Библиотеки, поставленные pip до 2.9 или вручную, держат __pycache__ рядом с
  # собой, а панель читает байткод из PYTHONPYCACHEPREFIX. Файлы .pyc вне
  # __pycache__ не трогаем: в пакетах Entware это сам код без исходников.
  # $1 — каталог с python3.*, $2 — каталог кэша байткода панели.
  for _pl_dir in "${1%/}"/python3*/site-packages; do
    provision_drop_tree_bytecode "$_pl_dir" "$2" || true
  done
}

provision_drop_idle_mihomo_traffic() {
  # Сборки с 23.09 по 01.10.2026 запускали учёт трафика Mihomo при любом наборе
  # модулей и копили базу в каталоге панели, даже если Mihomo не ставился. Без
  # модуля engine.mihomo её никто не откроет. Зовут, только когда модуля нет.
  # $1 — каталог состояния панели.
  _pt_dir="${1%/}"
  [ -n "$_pt_dir" ] && [ -d "$_pt_dir" ] || return 0
  rm -f "$_pt_dir/mihomo-traffic.sqlite3" "$_pt_dir/mihomo-traffic.sqlite3-wal" \
    "$_pt_dir/mihomo-traffic.sqlite3-shm" "$_pt_dir/mihomo-traffic.sqlite3-journal" 2>/dev/null || true
}

provision_drop_retired_updater_files() {
  # update.log и status.json писал самообновлятор панели, снятый 11.10.2026:
  # их больше никто не пишет и не читает. Замок и кэш архива в той же папке —
  # живые, ими пользуется обновление из окна модулей. $1 — папка обновлений.
  _pr_dir="${1%/}"
  [ -n "$_pr_dir" ] && [ -d "$_pr_dir" ] || return 0
  rm -f "$_pr_dir/update.log" "$_pr_dir"/update.log.[0-9]* "$_pr_dir/status.json" 2>/dev/null || true
}

provision_mihomo_templates() {
  # $1 — откуда брать шаблоны (архив или каталог панели), $2 — куда класть.
  _pm_src="$1"
  _pm_dest="$2"

  echo "[*] Устанавливаю шаблон Mihomo в $_pm_dest..."
  mkdir -p "$_pm_dest"

  for old in config_2.yaml umarcheh001.yaml; do
    if [ -f "$_pm_dest/$old" ]; then
      rm -f "$_pm_dest/$old" && echo "[*] Удалён старый шаблон $old"
    fi
  done

  for _pm_name in custom.yaml zkeen.yaml router-universal.yaml; do
    if [ "$_pm_name" = custom.yaml ] && [ -e "$_pm_dest/$_pm_name" ]; then
      continue
    fi
    if [ -f "$_pm_src/$_pm_name" ]; then
      cp -f "$_pm_src/$_pm_name" "$_pm_dest/$_pm_name"
      echo "[*] Установлен шаблон $_pm_name в $_pm_dest"
    else
      echo "[!] Не найден шаблон $_pm_name в $_pm_src"
    fi
  done

  # HWID subscription template (из внешнего проекта)
  if [ -f "$_pm_src/template.yaml" ]; then
    cp -f "$_pm_src/template.yaml" "$_pm_dest/template.yaml"
    rm -f "$_pm_dest/hwid_subscription_template.yaml"
    echo "[*] Установлен шаблон template.yaml в $_pm_dest"
  fi
}

# --- Совместимость ----------------------------------------------------------

provision_xray_dat_links() {
  # В шаблонах и правилах панели используется синтаксис ext:<имя>.dat:<список>.
  # Xray ищет такой файл рядом со своим бинарником, а панель хранит DAT в
  # отдельном каталоге — поэтому рядом с ядром кладутся ссылки.
  # $1 — каталог DAT, $2 — каталог ядра.
  _pd_dat="$1"
  _pd_bin="$2"

  [ -d "$_pd_dat" ] && [ -d "$_pd_bin" ] || return 0

  echo "[*] Xray DAT: создаю symlink *.dat из $_pd_dat в $_pd_bin (для ext:... )"
  for f in "$_pd_dat"/*.dat; do
    # Resolve symlinks in dat dir so /opt/sbin points to the real file.
    # (BusyBox usually supports `readlink -f`, but keep fallback.)
    src="$f"
    if command -v readlink >/dev/null 2>&1; then
      src="$(readlink -f "$f" 2>/dev/null || echo "$f")"
    fi
    [ -f "$src" ] || continue
    base="$(basename "$f")"
    # Не затираем реальные файлы (на всякий случай), только ссылки.
    if [ -e "$_pd_bin/$base" ] && [ ! -L "$_pd_bin/$base" ]; then
      continue
    fi
    ln -sf "$src" "$_pd_bin/$base" 2>/dev/null || true
  done
}

provision_routing_compat() {
  # Некоторые GeoSite датасеты (например v2fly) не содержат отдельных списков типа whatsapp-ads.
  # Если такие строки попали в /opt/etc/xray/configs/05_routing*.json, Xray не стартует.
  # В старых версиях панели этого списка не было. Исправляем мягко и только точечно.
  # $1 — файл routing.
  _pr_file="$1"

  [ -n "$_pr_file" ] && [ -f "$_pr_file" ] || return 0
  grep -q 'ext:geosite_v2fly.dat:whatsapp-ads' "$_pr_file" 2>/dev/null || return 0

  echo "[*] Compat: удаляю ext:geosite_v2fly.dat:whatsapp-ads из $_pr_file (иначе Xray не стартует)"
  ROUTING_FILE="$_pr_file" "$PYTHON_BIN" - <<'PYFIX' || true
import json, os, sys
path = os.environ.get('ROUTING_FILE')
if not path or not os.path.exists(path):
    sys.exit(0)
try:
    raw = open(path, 'r', encoding='utf-8', errors='replace').read()
    data = json.loads(raw)
except Exception:
    # The file is not plain JSON (or has comments): leave it alone.
    sys.exit(0)
TARGET = 'ext:geosite_v2fly.dat:whatsapp-ads'
changed = False

def walk(x):
    global changed
    if isinstance(x, list):
        out = []
        for i in x:
            if i == TARGET:
                changed = True
                continue
            out.append(walk(i))
        return out
    if isinstance(x, dict):
        return {k: walk(v) for k, v in x.items()}
    return x

new = walk(data)
if changed:
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(new, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.replace(tmp, path)
PYFIX
}

# --- BUILD.json -------------------------------------------------------------
# Небольшой файл с метаданными сборки: его показывает DevTools и по нему панель
# решает, есть ли обновление.

json_escape() {
  # minimal JSON string escape
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

extract_json_field() {
  # extract "field": "value" from a small JSON file without jq
  _field="$1"
  _file="$2"
  [ -f "$_file" ] || return 0
  grep -o "\"$_field\"[[:space:]]*:[[:space:]]*\"[^\"]*\"" "$_file" 2>/dev/null \
    | head -n 1 \
    | sed -E 's/.*:[[:space:]]*\"([^\"]*)\".*/\1/' \
    || true
}

extract_json_bare() {
  # extract "field": <literal> (true/false/null/number) — values without quotes
  _field="$1"
  _file="$2"
  [ -f "$_file" ] || return 0
  grep -o "\"$_field\"[[:space:]]*:[[:space:]]*[A-Za-z0-9._-]*" "$_file" 2>/dev/null \
    | head -n 1 \
    | sed -E 's/.*:[[:space:]]*//' \
    || true
}

provision_build_json() {
  # $1 — BUILD.json устанавливаемой сборки (штамп кладёт build_user_archive.py),
  # $2 — BUILD.json установленной панели, он же переписывается.
  #
  # Штамп — версия, коммит, сумма дерева — принадлежит сборке и берётся из неё.
  # Раскладка файлов этот файл не кладёт: он не принадлежит ни одному модулю,
  # и без чтения из архива панель продолжала бы называть себя прежней версией.
  # Репозиторий и канал обновлений выбирает владелец — они берутся из панели.
  #
  # base_commit — коммит, с которого началась упаковка, а не тот, что внутри архива:
  # релиз собирается ДО коммита, поэтому рабочее дерево обычно уже впереди. В таком
  # случае dirty=true, commit не заполняется, а version несёт суффикс -dirty.
  # Опознать сборку точно можно только по tree_sha256.
  #
  # Параметры можно передать через окружение (например, при сборке релиза):
  #   XKEEN_UI_UPDATE_REPO, XKEEN_UI_UPDATE_CHANNEL, XKEEN_UI_VERSION, XKEEN_UI_COMMIT
  _pb_target="$2"
  _pb_stamp="$1"
  [ -f "$_pb_stamp" ] || _pb_stamp="$_pb_target"

  _pb_version="$(extract_json_field version "$_pb_stamp")"
  _pb_commit="$(extract_json_field commit "$_pb_stamp")"
  _pb_base_commit="$(extract_json_field base_commit "$_pb_stamp")"
  _pb_tree_sha="$(extract_json_field tree_sha256 "$_pb_stamp")"
  _pb_dirty="$(extract_json_bare dirty "$_pb_stamp")"
  _pb_repo="$(extract_json_field repo "$_pb_target")"
  _pb_channel="$(extract_json_field channel "$_pb_target")"

  _pb_repo="${XKEEN_UI_UPDATE_REPO:-${_pb_repo:-umarcheh001/Xkeen-UI}}"
  # BUILD.json identifies what is installed, not the persisted choice of what
  # to check next. The selected channel lives in module-update-channel.json.
  _pb_channel="${XKEEN_UI_UPDATE_CHANNEL:-$(extract_json_field channel "$_pb_stamp")}"
  if [ -z "$_pb_channel" ]; then
    case "$_pb_version" in
      *-*) _pb_channel="prerelease" ;;
      *) _pb_channel="stable" ;;
    esac
  fi
  _pb_version="${XKEEN_UI_VERSION:-$_pb_version}"
  _pb_commit="${XKEEN_UI_COMMIT:-$_pb_commit}"
  case "$_pb_dirty" in
    true|false) ;;
    *)          _pb_dirty="" ;;
  esac
  _pb_utc="$(date -u +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || date +"%Y-%m-%dT%H:%M:%SZ")"

  _pb_tmp="$(dirname "$_pb_target")/.BUILD.json.tmp"
  {
    echo "{"
    echo "  \"repo\": \"$(json_escape "$_pb_repo")\","
    echo "  \"channel\": \"$(json_escape "$_pb_channel")\","
    if [ -n "$_pb_version" ]; then
      echo "  \"version\": \"$(json_escape "$_pb_version")\","
    else
      echo "  \"version\": null,"
    fi
    if [ -n "$_pb_commit" ]; then
      echo "  \"commit\": \"$(json_escape "$_pb_commit")\","
    else
      echo "  \"commit\": null,"
    fi
    if [ -n "$_pb_base_commit" ]; then
      echo "  \"base_commit\": \"$(json_escape "$_pb_base_commit")\","
    else
      echo "  \"base_commit\": null,"
    fi
    if [ -n "$_pb_dirty" ]; then
      echo "  \"dirty\": $_pb_dirty,"
    else
      echo "  \"dirty\": null,"
    fi
    if [ -n "$_pb_tree_sha" ]; then
      echo "  \"tree_sha256\": \"$(json_escape "$_pb_tree_sha")\","
    else
      echo "  \"tree_sha256\": null,"
    fi
    echo "  \"built_utc\": \"$(json_escape "$_pb_utc")\","
    echo "  \"source\": \"install.sh\","
    echo "  \"artifact\": null"
    echo "}"
  } > "$_pb_tmp" 2>/dev/null || true

  if [ -s "$_pb_tmp" ]; then
    mv -f "$_pb_tmp" "$_pb_target" 2>/dev/null || true
  fi
}

# --- Скрипт удаления панели -------------------------------------------------

provision_uninstall_script() {
  # $1 — uninstall.sh из устанавливаемого архива, $2 — куда класть.
  #
  # Скрипт не принадлежит ни одному модулю, поэтому раскладка профиля его не
  # кладёт. Без него панель нечем удалить, но это не повод останавливать
  # установку: любая неудача здесь — только строка в журнале.
  _pu_source="$1"
  _pu_target="$2"
  _pu_new="$_pu_target.xk-new"

  [ -f "$_pu_source" ] || return 0
  if [ -f "$_pu_target" ] && cmp -s "$_pu_source" "$_pu_target" 2>/dev/null; then
    return 0
  fi
  if cp -f "$_pu_source" "$_pu_new" 2>/dev/null && mv -f "$_pu_new" "$_pu_target" 2>/dev/null; then
    return 0
  fi
  rm -f "$_pu_new" 2>/dev/null || true
  echo "[!] Не удалось положить скрипт удаления панели: $_pu_target"
  return 0
}

# --- Служба автозапуска -----------------------------------------------------

provision_init_script() {
  # $1 — текст службы (scripts/panel_init.sh), $2 — куда ставить, $3 — порт панели.
  #
  # Прежняя служба заменяется одним переименованием: что бы ни случилось
  # посреди записи, в init.d лежит либо прежний скрипт целиком, либо новый.
  # Ошибка здесь не глотается — без службы панель не переживёт перезагрузку.
  _pi_template="$1"
  _pi_target="$2"
  _pi_port="$3"
  _pi_new="$_pi_target.xk-new"

  if [ ! -f "$_pi_template" ]; then
    echo "[!] Не найден текст службы автозапуска: $_pi_template"
    return 1
  fi
  case "$_pi_port" in
    ''|*[!0-9]*)
      echo "[!] Порт панели для службы автозапуска не задан: '$_pi_port'"
      return 1
      ;;
  esac

  if ! sed "s/__XKEEN_UI_PORT__/$_pi_port/g" "$_pi_template" > "$_pi_new" || [ ! -s "$_pi_new" ]; then
    rm -f "$_pi_new" 2>/dev/null || true
    echo "[!] Не удалось подготовить службу автозапуска $_pi_target"
    return 1
  fi
  chmod +x "$_pi_new"
  if ! mv -f "$_pi_new" "$_pi_target"; then
    rm -f "$_pi_new" 2>/dev/null || true
    return 1
  fi
}

# --- Пакеты Entware ---------------------------------------------------------
# `opkg update` качает списки пакетов с зеркала из настроек роутера и ждёт его
# без ограничения. Зеркало, которое то отвечает, то нет, подвешивало установку
# на десять минут без единой строки на экране. Здесь у запроса есть предел
# времени, а если зеркало не ответило — списки берутся один раз с официального
# источника через временный файл настроек. Настройки роутера не меняются.
#
#   XKEEN_OPKG_UPDATE_TIMEOUT — предел ожидания, секунд (по умолчанию 120)
#   XKEEN_OPKG_FALLBACK=0     — не обращаться к официальному источнику
#   XKEEN_OPKG_CONF           — файл настроек opkg (по умолчанию /opt/etc/opkg.conf)

PROVISION_OPKG_OFFICIAL="${XKEEN_OPKG_OFFICIAL_URL:-http://bin.entware.net}"
PROVISION_OPKG_CONF=""
PROVISION_OPKG_TMP=""
PROVISION_ERROR=""
PROVISION_WGET_SSL="${XKEEN_WGET_SSL:-/opt/libexec/wget-ssl}"
PROVISION_SSL_CERTS="${XKEEN_SSL_CERTS:-/opt/etc/ssl/certs}"
PROVISION_CURL="${XKEEN_CURL:-curl}"
PROVISION_OPKG_TRIED=" "
# Без чего установка не пройдёт: зеркало, у которого этого нет, пропускается.
PROVISION_OPKG_REQUIRED="python3 python3-pip python3-cryptography wget-ssl ca-bundle"
# Установщик подставляет список из распакованного архива, запуск командой — тот,
# что лежит рядом со скриптом.
PROVISION_MIRRORS_FILE="${XKEEN_ENTWARE_MIRRORS:-$UI_DIR/scripts/entware_mirrors.txt}"
PROVISION_WGET_DIR=""
PROVISION_PATH_BEFORE=""

provision_fail() {
  # Причина остановки для того, кто вызвал: он решает, как её показать.
  PROVISION_ERROR="$1"
  echo "[!] $1"
}

provision_descendants() {
  # Назвать все процессы, запущенные процессом $1, вместе с их потомками. На
  # роутере нет ни pkill, ни `ps -o`, поэтому родитель читается из
  # /proc/<pid>/stat: после имени в скобках идут состояние и номер родителя.
  _pd_parent="$1"
  for _pd_stat in /proc/[0-9]*/stat; do
    [ -r "$_pd_stat" ] || continue
    _pd_line="$(cat "$_pd_stat" 2>/dev/null)" || continue
    _pd_child="${_pd_line%% *}"
    _pd_after_name="${_pd_line##*) }"
    _pd_ppid="${_pd_after_name#* }"
    _pd_ppid="${_pd_ppid%% *}"
    [ "$_pd_ppid" = "$_pd_parent" ] || continue
    echo "$_pd_child"
    # opkg запускает wget через оболочку: нужны и внуки. В подоболочке, чтобы
    # вложенный обход не затёр переменные этого.
    ( provision_descendants "$_pd_child" )
  done
}

provision_pid_running() {
  # Работает ли ещё процесс $1. Завершившийся, которого оболочка не успела
  # забрать, для `kill -0` существует: не все оболочки забирают фоновые
  # процессы сами, и без этой проверки ожидание шло бы до самого предела.
  kill -0 "$1" 2>/dev/null || return 1
  _pr_stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 0
  case "$_pr_stat" in
    *") Z "*) return 1 ;;
  esac
  return 0
}

provision_run_limited() {
  # $1 — предел в секундах, дальше команда. Код 124 — не уложилась в срок.
  _pl_limit="$1"
  shift
  "$@" &
  _pl_pid=$!
  _pl_waited=0
  while provision_pid_running "$_pl_pid"; do
    if [ "$_pl_waited" -ge "$_pl_limit" ]; then
      # Сначала те, кого команда запустила сама: opkg ждёт свой wget, и без
      # этого тот остался бы висеть до собственного предела.
      # Команду сперва замораживаем: иначе, пока снимается один её потомок,
      # она успевает запустить следующего (opkg переходит к следующему
      # источнику), и тот остаётся сиротой.
      kill -STOP "$_pl_pid" 2>/dev/null || true
      _pl_tree="$(provision_descendants "$_pl_pid")"
      for _pl_child in $_pl_tree; do
        kill "$_pl_child" 2>/dev/null || true
      done
      kill "$_pl_pid" 2>/dev/null || true
      kill -CONT "$_pl_pid" 2>/dev/null || true
      sleep 1
      # Просьбу завершиться процесс вправе не услышать, а после гибели команды
      # её потомков по родителю уже не найти: список собран заранее.
      for _pl_child in $_pl_tree; do
        kill -9 "$_pl_child" 2>/dev/null || true
      done
      kill -9 "$_pl_pid" 2>/dev/null || true
      wait "$_pl_pid" 2>/dev/null || true
      return 124
    fi
    sleep 1
    _pl_waited=$((_pl_waited + 1))
  done
  wait "$_pl_pid"
}

provision_wget_ssl_path() {
  # opkg качает командой `wget` из PATH. Первым на роутерах стоит wget из
  # BusyBox (/opt/usr/bin/wget), а он на https падает с Segmentation fault —
  # источник по https в opkg.conf не отвечал, хотя wget-ssl установлен. На
  # время своей работы ставим wget-ssl первым в PATH: системный PATH и ссылки
  # в /opt/bin не меняются, чужие скрипты по-прежнему получают свой wget.
  [ -n "$PROVISION_WGET_DIR" ] && return 0
  [ -x "$PROVISION_WGET_SSL" ] || return 1
  PROVISION_WGET_DIR="${TMPDIR:-/tmp}/xkeen-wget-$$"
  if ! mkdir -p "$PROVISION_WGET_DIR" || ! ln -sf "$PROVISION_WGET_SSL" "$PROVISION_WGET_DIR/wget"; then
    rm -rf "$PROVISION_WGET_DIR" 2>/dev/null || true
    PROVISION_WGET_DIR=""
    return 1
  fi
  PROVISION_PATH_BEFORE="$PATH"
  PATH="$PROVISION_WGET_DIR:$PATH"
  export PATH
}

provision_wget_ssl_restore() {
  [ -n "$PROVISION_WGET_DIR" ] || return 0
  rm -rf "$PROVISION_WGET_DIR" 2>/dev/null || true
  PROVISION_WGET_DIR=""
  PATH="$PROVISION_PATH_BEFORE"
  export PATH
}

provision_ssl_certs_present() {
  # Корневые сертификаты: без них wget-ssl не проверит ни один https-источник.
  [ -n "$(ls "$PROVISION_SSL_CERTS" 2>/dev/null)" ]
}

provision_https_ready() {
  # Может ли opkg ходить к источникам по https прямо сейчас.
  [ -n "$PROVISION_WGET_DIR" ] && provision_ssl_certs_present
}

provision_wget_ssl() {
  # wget-ssl и ca-bundle — обязательные пакеты: без них opkg не получит ни
  # списка, ни пакетов по https. Панель работает и без них, поэтому неудача —
  # строка в журнале, а не остановка установки или обновления.
  if [ -x "$PROVISION_WGET_SSL" ] && provision_ssl_certs_present; then
    provision_wget_ssl_path || true
    return 0
  fi
  echo "[*] wget-ssl или корневые сертификаты не найдены. Устанавливаю через Entware (opkg)..."
  if ensure_opkg_bin && provision_opkg_update && provision_opkg install wget-ssl ca-bundle \
      && [ -x "$PROVISION_WGET_SSL" ] && provision_ssl_certs_present; then
    provision_wget_ssl_path || true
    return 0
  fi
  echo "[!] wget-ssl установить не удалось: источники Entware по https будут недоступны."
  echo "    Поставь вручную: opkg install wget-ssl ca-bundle"
  return 1
}

provision_curl_get() {
  # $1 — адрес, $2 — куда сохранить, $3 — предел в секундах.
  "$PROVISION_CURL" -fsSL --connect-timeout 15 --max-time "$3" -o "$2" "$1" 2>/dev/null && return 0
  _pg_status=$?
  case "$_pg_status" in
    35|60|77)
      # Сертификат не проверить: корневых сертификатов на роутере ещё нет —
      # их и несёт эта ступень. Без проверки, как и источники по http.
      echo "[*] Сертификат $1 проверить нечем (корневых сертификатов ещё нет) — качаю без проверки, как по http."
      "$PROVISION_CURL" -fsSLk --connect-timeout 15 --max-time "$3" -o "$2" "$1" 2>/dev/null && return 0
      ;;
  esac
  return 1
}

provision_opkg_arch() {
  # Каталог архитектуры из основного источника: aarch64-k3.10, mipsel-k3.4 …
  sed -n -E 's#^src/gz[[:space:]]+[^[:space:]]+[[:space:]]+[a-z]+://.*/((aarch64|armv5|armv7|mips|mipsel|x64)[^/[:space:]]*-k[0-9.]+)(/[^[:space:]]*)?[[:space:]]*$#\1#p' "$1" 2>/dev/null | head -n 1
}

provision_bootstrap_closure() {
  # $1 — список пакетов (Packages), $2 — установленные через пробел.
  # Печатает «файл sha256» для wget-ssl, ca-bundle и тех зависимостей, которых
  # на роутере нет; «MISSING имя» — чего нет в списке.
  awk -v want="wget-ssl ca-bundle" -v have="$2" '
    /^Package: /  { p = $2; next }
    /^Depends: /  { sub(/^Depends: /, ""); dep[p] = $0; next }
    /^Provides: / { sub(/^Provides: /, ""); n = split($0, a, /, */)
                    for (i = 1; i <= n; i++) { x = a[i]; sub(/ .*/, "", x); if (!(x in prov)) prov[x] = p }
                    next }
    /^Filename: / { file[p] = $2; next }
    /^SHA256sum: / { sum[p] = $2; next }
    END {
      tail = split(want, queue, " ")
      for (head = 1; head <= tail; head++) {
        d = queue[head]
        if (index(have, " " d " ")) continue
        pk = (d in file) ? d : prov[d]
        if (pk == "") { print "MISSING " d; continue }
        if (index(have, " " pk " ") || (pk in seen)) continue
        seen[pk] = 1
        print file[pk], sum[pk]
        m = split(dep[pk], ds, /, */)
        for (j = 1; j <= m; j++) { x = ds[j]; sub(/ .*/, "", x); if (x != "") queue[++tail] = x }
      }
    }' "$1"
}

provision_wget_ssl_bootstrap() {
  # Последняя ступень, когда по http не ответил никто, а wget-ssl нет (первая
  # установка): wget-ssl и сертификаты приносит curl — он умеет https. Берём
  # список пакетов, качаем wget-ssl, ca-bundle и недостающие зависимости,
  # сверяем SHA256 по списку и ставим из файлов. Дальше opkg идёт по https сам.
  # $1 — настройки роутера, $2 — предел на один запрос.
  if ! "$PROVISION_CURL" --version 2>/dev/null | grep -qi '^Protocols:.*https'; then
    echo "[!] curl с поддержкой https не найден: wget-ssl принести нечем."
    return 1
  fi
  if ! command -v sha256sum >/dev/null 2>&1; then
    echo "[!] Нет sha256sum: скачанные пакеты не проверить, ставить их не буду."
    return 1
  fi
  _pb_arch="$(provision_opkg_arch "$1")"
  [ -n "$_pb_arch" ] || return 1
  _pb_dir="${TMPDIR:-/tmp}/xkeen-bootstrap-$$"
  rm -rf "$_pb_dir" 2>/dev/null || true
  mkdir -p "$_pb_dir" || return 1
  _pb_have=" $("$OPKG_BIN" list-installed 2>/dev/null | cut -d' ' -f1 | tr '\n' ' ') "
  _pb_done=1
  for _pb_base in "https://${PROVISION_OPKG_OFFICIAL#*://}" $(provision_opkg_mirrors '^https://'); do
    echo "[*] Беру wget-ssl через curl с $_pb_base..."
    if ! provision_curl_get "$_pb_base/$_pb_arch/Packages.gz" "$_pb_dir/Packages.gz" "$2" \
        || ! { gzip -dc "$_pb_dir/Packages.gz" 2>/dev/null || zcat "$_pb_dir/Packages.gz" 2>/dev/null; } > "$_pb_dir/Packages"; then
      echo "[!] $_pb_base не отдал список пакетов."
      continue
    fi
    provision_bootstrap_closure "$_pb_dir/Packages" "$_pb_have" > "$_pb_dir/want" || continue
    if grep -q '^MISSING ' "$_pb_dir/want"; then
      echo "[!] В списке $_pb_base нет пакетов:$(sed -n 's/^MISSING / /p' "$_pb_dir/want" | tr -d '\n')"
      continue
    fi
    _pb_files=""
    _pb_ok=1
    while read -r _pb_file _pb_sum; do
      _pb_local="$_pb_dir/${_pb_file##*/}"
      if ! provision_curl_get "$_pb_base/$_pb_arch/$_pb_file" "$_pb_local" "$2"; then
        echo "[!] $_pb_base не отдал $_pb_file."
        _pb_ok=0
        break
      fi
      if [ "$(sha256sum "$_pb_local" | cut -d' ' -f1)" != "$_pb_sum" ]; then
        echo "[!] $_pb_file: SHA256 не совпадает со списком — не ставлю."
        _pb_ok=0
        break
      fi
      _pb_files="$_pb_files $_pb_local"
    done < "$_pb_dir/want"
    [ "$_pb_ok" -eq 1 ] && [ -n "$_pb_files" ] || continue
    # shellcheck disable=SC2086
    if "$OPKG_BIN" install $_pb_files && [ -x "$PROVISION_WGET_SSL" ]; then
      echo "[*] wget-ssl поставлен из пакетов, скачанных через curl."
      _pb_done=0
    else
      echo "[!] opkg не смог поставить wget-ssl из скачанных пакетов."
    fi
    break
  done
  rm -rf "$_pb_dir" 2>/dev/null || true
  [ "$_pb_done" -eq 0 ] || return 1
  provision_wget_ssl_path
}

provision_opkg() {
  # opkg с тем источником, который ответил на provision_opkg_update.
  provision_wget_ssl_path || true
  if [ -n "$PROVISION_OPKG_CONF" ]; then
    "$OPKG_BIN" -f "$PROVISION_OPKG_CONF" "$@"
  else
    "$OPKG_BIN" "$@"
  fi
}

provision_opkg_sources() {
  # Откуда opkg берёт пакеты — для сообщения, которое поймёт владелец роутера.
  sed -n 's/^src\/gz[[:space:]][[:space:]]*[^[:space:]]*[[:space:]][[:space:]]*//p' "$1" 2>/dev/null | tr '\n' ' '
}

provision_opkg_source_conf() {
  # $1 — настройки роутера, $2 — куда записать те же настройки с источником $3.
  # Каталог архитектуры (aarch64-k3.10, mipsel-k3.4 …) и всё за ним остаются
  # как есть: меняется только то, что стоит перед ними.
  _pc_source="$1"
  _pc_target="$2"
  _pc_base="$3"
  _pc_lists="$(dirname "$_pc_target")/lists"
  mkdir -p "$_pc_lists" || return 1
  sed -E \
    -e "s#^(src/gz[[:space:]]+[^[:space:]]+[[:space:]]+)[a-z]+://.*/((aarch64|armv5|armv7|mips|mipsel|x64)[^/[:space:]]*-k[0-9.]+(/[^[:space:]]*)?)[[:space:]]*\$#\\1$_pc_base/\\2#" \
    -e "s#^lists_dir[[:space:]]+([^[:space:]]+)[[:space:]]+.*\$#lists_dir \\1 $_pc_lists#" \
    "$_pc_source" > "$_pc_target" || return 1
  grep -q "^src/gz[[:space:]].*$_pc_base/" "$_pc_target"
}

provision_opkg_candidates() {
  # Запасные источники по порядку: официальный по http, зеркала по http, затем
  # по https официальный и зеркала — только если opkg качает через wget-ssl:
  # wget из BusyBox на https падает. Зеркала приезжают в архиве
  # (scripts/entware_mirrors.txt), их собирает сборщик архива.
  echo "$PROVISION_OPKG_OFFICIAL"
  provision_opkg_mirrors '^http://'
  provision_https_ready || return 0
  echo "https://${PROVISION_OPKG_OFFICIAL#*://}"
  provision_opkg_mirrors '^https://'
}

provision_opkg_mirrors() {
  # Строки списка зеркал, подходящие под $1; CR от правки на Windows — прочь.
  tr -d '\r' < "$PROVISION_MIRRORS_FILE" 2>/dev/null | grep "$1" || true
}

provision_opkg_spare_limit() {
  # Предел для запасного источника: их может быть с десяток, и по основному
  # пределу каждому установка висела бы минутами. Не больше основного.
  _ps_main="${XKEEN_OPKG_UPDATE_TIMEOUT:-120}"
  case "$_ps_main" in
    ''|*[!0-9]*) _ps_main=120 ;;
  esac
  _ps_spare="${XKEEN_OPKG_MIRROR_TIMEOUT:-45}"
  case "$_ps_spare" in
    ''|*[!0-9]*) _ps_spare=45 ;;
  esac
  [ "$_ps_spare" -gt "$_ps_main" ] && _ps_spare="$_ps_main"
  echo "$_ps_spare"
}

provision_opkg_try_source() {
  # $1 — настройки роутера, $2 — источник, $3 — предел. 0 — список получен,
  # дальше provision_opkg берёт пакеты оттуда же.
  PROVISION_OPKG_TMP="${TMPDIR:-/tmp}/xkeen-opkg-$$"
  rm -rf "$PROVISION_OPKG_TMP" 2>/dev/null || true
  if ! mkdir -p "$PROVISION_OPKG_TMP" || ! provision_opkg_source_conf "$1" "$PROVISION_OPKG_TMP/opkg.conf" "$2"; then
    provision_opkg_drop_tmp
    return 1
  fi
  echo "[*] Беру список пакетов с $2 (настройки роутера не меняются)..."
  _pt_status=0
  _pt_started="$(date +%s 2>/dev/null || echo 0)"
  provision_opkg_limited "$3" "$PROVISION_OPKG_TMP/opkg.conf" -f "$PROVISION_OPKG_TMP/opkg.conf" update || _pt_status=$?
  if [ "$_pt_status" -ne 0 ] && ! provision_opkg_main_list_fresh "$PROVISION_OPKG_TMP/opkg.conf" "$_pt_started"; then
    if [ "$_pt_status" -eq 124 ]; then
      echo "[!] $2 не ответил за $3 с."
    else
      echo "[!] $2 не ответил (код $_pt_status)."
    fi
    provision_opkg_drop_tmp
    return 1
  fi
  if ! provision_opkg_list_complete "$PROVISION_OPKG_TMP/opkg.conf" "$2"; then
    provision_opkg_drop_tmp
    return 1
  fi
  echo "[*] Список пакетов получен с $2; пакеты ставлю оттуда же."
  PROVISION_OPKG_CONF="$PROVISION_OPKG_TMP/opkg.conf"
  return 0
}

provision_opkg_list_complete() {
  # Есть ли в списке зеркала $2 пакеты, без которых установка не пройдёт.
  # Зеркало может отставать от официального (так было с entware.diversion.ch);
  # без нужного пакета оно бесполезно — идём к следующему. Официальный
  # источник полон по определению и не проверяется.
  case "$2" in
    "$PROVISION_OPKG_OFFICIAL"|"https://${PROVISION_OPKG_OFFICIAL#*://}") return 0 ;;
  esac
  _pl_name="$(sed -n 's/^src\/gz[[:space:]][[:space:]]*\([^[:space:]]*\)[[:space:]].*/\1/p' "$1" 2>/dev/null | head -n 1)"
  _pl_dir="$(sed -n 's/^lists_dir[[:space:]][[:space:]]*[^[:space:]]*[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p' "$1" 2>/dev/null | head -n 1)"
  _pl_missing=""
  for _pl_pkg in $PROVISION_OPKG_REQUIRED; do
    grep -q "^Package: $_pl_pkg\$" "$_pl_dir/$_pl_name" 2>/dev/null || _pl_missing="$_pl_missing $_pl_pkg"
  done
  [ -z "$_pl_missing" ] && return 0
  echo "[!] В списке $2 нет нужных пакетов:$_pl_missing — беру следующий источник."
  return 1
}

provision_file_mtime() {
  date -r "$1" +%s 2>/dev/null || stat -c %Y "$1" 2>/dev/null || echo 0
}

provision_opkg_main_list_fresh() {
  # $1 — настройки opkg, $2 — время (секунды), раньше которого список старый.
  # Получен ли список основного источника — первого `src/gz` в настройках.
  #
  # Код возврата `opkg update` на это не отвечает: он ненулевой, если не
  # ответил ЛЮБОЙ источник, включая сторонние, которые владелец добавил рядом
  # (на роутерах встречаются источники по https, которых wget прошивки не
  # умеет). Основной список при этом получен, и пакеты ставить можно.
  _pm_conf="$1"
  _pm_since="$2"
  _pm_name="$(sed -n 's/^src\/gz[[:space:]][[:space:]]*\([^[:space:]]*\)[[:space:]].*/\1/p' "$_pm_conf" 2>/dev/null | head -n 1)"
  _pm_dir="$(sed -n 's/^lists_dir[[:space:]][[:space:]]*[^[:space:]]*[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p' "$_pm_conf" 2>/dev/null | head -n 1)"
  [ -n "$_pm_name" ] && [ -n "$_pm_dir" ] || return 1
  [ -s "$_pm_dir/$_pm_name" ] || return 1
  [ "$(provision_file_mtime "$_pm_dir/$_pm_name")" -ge "$_pm_since" ]
}

provision_opkg_tmp_dir() {
  # Где opkg держит свои временные каталоги: `option tmp_dir` в настройках,
  # иначе место по умолчанию в Entware.
  _pt_dir="$(sed -n 's/^option[[:space:]][[:space:]]*tmp_dir[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p' "$1" 2>/dev/null | head -n 1)"
  echo "${XKEEN_OPKG_TMP_DIR:-${_pt_dir:-/opt/tmp}}"
}

provision_opkg_limited() {
  # $1 — предел в секундах, $2 — настройки opkg, дальше его аргументы.
  #
  # opkg, снятый по пределу времени, свой временный каталог за собой не
  # убирает: после каждого зависшего запроса на накопителе оставался бы
  # `opkg-XXXXXX`. Убираются только каталоги, появившиеся за этот вызов; второй
  # opkg в это же время работать не может — у него общий замок.
  _pq_limit="$1"
  _pq_dir="$(provision_opkg_tmp_dir "$2")"
  shift 2
  _pq_before="$(ls -d "$_pq_dir"/opkg-* 2>/dev/null || true)"
  _pq_status=0
  provision_run_limited "$_pq_limit" "$OPKG_BIN" "$@" || _pq_status=$?
  if [ "$_pq_status" -eq 124 ]; then
    for _pq_left in "$_pq_dir"/opkg-*; do
      [ -d "$_pq_left" ] || continue
      if printf '%s\n' "$_pq_before" | grep -qxF "$_pq_left"; then
        continue
      fi
      rm -rf "$_pq_left" 2>/dev/null || true
    done
  fi
  return "$_pq_status"
}

provision_opkg_update() {
  # Обновить списки пакетов. 0 — списки есть (с зеркала роутера или с
  # официального источника, тогда PROVISION_OPKG_CONF указывает на временные
  # настройки и provision_opkg ими пользуется).
  _pu_conf="${XKEEN_OPKG_CONF:-/opt/etc/opkg.conf}"
  _pu_limit="${XKEEN_OPKG_UPDATE_TIMEOUT:-120}"
  case "$_pu_limit" in
    ''|*[!0-9]*) _pu_limit=120 ;;
  esac

  PROVISION_OPKG_CONF=""
  provision_wget_ssl_path || true
  _pu_status=0
  _pu_started="$(date +%s 2>/dev/null || echo 0)"
  provision_opkg_limited "$_pu_limit" "$_pu_conf" update || _pu_status=$?
  [ "$_pu_status" -eq 0 ] && return 0
  if provision_opkg_main_list_fresh "$_pu_conf" "$_pu_started"; then
    echo "[*] Часть источников пакетов не ответила, но основной список Entware получен."
    return 0
  fi

  _pu_sources="$(provision_opkg_sources "$_pu_conf")"
  if [ "$_pu_status" -eq 124 ]; then
    echo "[!] Источник пакетов Entware не ответил за $_pu_limit с: $_pu_sources"
  else
    echo "[!] Не удалось получить список пакетов Entware (код $_pu_status): $_pu_sources"
  fi

  if [ "${XKEEN_OPKG_FALLBACK:-1}" = "0" ]; then
    echo "[*] Обращение к официальному источнику Entware отключено (XKEEN_OPKG_FALLBACK=0)."
    return 1
  fi
  [ -f "$_pu_conf" ] || return 1

  _pu_spare="$(provision_opkg_spare_limit)"
  PROVISION_OPKG_TRIED=" "
  provision_opkg_walk "$_pu_conf" "$_pu_spare" && return 0
  if ! provision_https_ready; then
    if provision_wget_ssl_bootstrap "$_pu_conf" "$_pu_spare"; then
      provision_opkg_walk "$_pu_conf" "$_pu_spare" && return 0
    else
      echo "    Источники по https без wget-ssl недоступны. Когда сеть будет: opkg install wget-ssl ca-bundle"
    fi
  fi
  echo "[!] Ни один источник Entware не ответил."
  return 1
}

provision_opkg_walk() {
  # Пройти запасные источники, которых ещё не спрашивали. $1 — настройки
  # роутера, $2 — предел на источник.
  for _pw_base in $(provision_opkg_candidates); do
    case "$PROVISION_OPKG_TRIED" in
      *" $_pw_base "*) continue ;;
    esac
    PROVISION_OPKG_TRIED="$PROVISION_OPKG_TRIED$_pw_base "
    # Источник из настроек роутера уже не ответил: второй раз его не спрашиваем.
    grep -q "^src/gz[[:space:]].*$_pw_base/" "$1" 2>/dev/null && continue
    provision_opkg_try_source "$1" "$_pw_base" "$2" && return 0
  done
  return 1
}

provision_opkg_drop_tmp() {
  [ -n "$PROVISION_OPKG_TMP" ] && rm -rf "$PROVISION_OPKG_TMP" 2>/dev/null || true
  PROVISION_OPKG_TMP=""
  PROVISION_OPKG_CONF=""
}

provision_opkg_cleanup() {
  provision_opkg_drop_tmp
  provision_wget_ssl_restore
}

# --- Библиотеки Python ------------------------------------------------------
# Панели нужны flask и cryptography; gevent — по возможности (без него нет
# WebSocket, панель работает через опрос). Сначала пакеты Entware: они собраны
# под каждую архитектуру роутеров; затем pip с запасными индексами.

PIP_PRIMARY_INDEX_DEFAULT="https://pypi.org/simple"
PIP_FALLBACK_INDEX_DEFAULT="https://mirrors.aliyun.com/pypi/simple/"
PIP_HTTP_FALLBACK_INDEX_DEFAULT="http://mirrors.aliyun.com/pypi/simple/"
PIP_HTTP_EXTRA_INDEX_DEFAULT="http://mirror.yandex.ru/pypi/simple/"
PIP_TRUSTED_HOSTS_DEFAULT="mirrors.aliyun.com mirror.yandex.ru"
PIP_REPAIR_ATTEMPTED=0

append_pip_index_candidate() {
  URL="$1"
  [ -n "$URL" ] || return 0

  case " $PIP_INDEX_CANDIDATES " in
    *" $URL "*) return 0 ;;
  esac

  if [ -n "${PIP_INDEX_CANDIDATES:-}" ]; then
    PIP_INDEX_CANDIDATES="$PIP_INDEX_CANDIDATES $URL"
  else
    PIP_INDEX_CANDIDATES="$URL"
  fi
}

python_ssl_available() {
  [ -x "$PYTHON_BIN" ] || return 1
  "$PYTHON_BIN" -c "import ssl" >/dev/null 2>&1
}

build_pip_index_candidates() {
  PIP_INDEX_CANDIDATES=""
  append_pip_index_candidate "${XKEEN_PIP_INDEX_URL:-}"
  if python_ssl_available; then
    append_pip_index_candidate "$PIP_PRIMARY_INDEX_DEFAULT"
    append_pip_index_candidate "${XKEEN_PIP_FALLBACK_INDEX_URL:-$PIP_FALLBACK_INDEX_DEFAULT}"
  else
    append_pip_index_candidate "${XKEEN_PIP_HTTP_INDEX_URL:-$PIP_HTTP_FALLBACK_INDEX_DEFAULT}"
    append_pip_index_candidate "${XKEEN_PIP_HTTP_EXTRA_INDEX_URL:-$PIP_HTTP_EXTRA_INDEX_DEFAULT}"
    append_pip_index_candidate "${XKEEN_PIP_FALLBACK_INDEX_URL:-}"
  fi
}

append_pip_trusted_host_candidate() {
  HOST="$1"
  [ -n "$HOST" ] || return 0

  case "$HOST" in
    *[!A-Za-z0-9._-]*) return 0 ;;
  esac

  case " $PIP_TRUSTED_HOST_CANDIDATES " in
    *" $HOST "*) return 0 ;;
  esac

  if [ -n "${PIP_TRUSTED_HOST_CANDIDATES:-}" ]; then
    PIP_TRUSTED_HOST_CANDIDATES="$PIP_TRUSTED_HOST_CANDIDATES $HOST"
  else
    PIP_TRUSTED_HOST_CANDIDATES="$HOST"
  fi
}

pip_index_host() {
  URL="$1"
  case "$URL" in
    http://*|https://*)
      HOST="${URL#*://}"
      HOST="${HOST%%/*}"
      HOST="${HOST%%:*}"
      echo "$HOST"
      ;;
  esac
}

build_pip_trusted_host_candidates() {
  PIP_TRUSTED_HOST_CANDIDATES=""
  HAS_HTTP_PIP_INDEX=0

  if [ -n "${XKEEN_PIP_TRUSTED_HOSTS:-}" ]; then
    for HOST in $XKEEN_PIP_TRUSTED_HOSTS; do
      append_pip_trusted_host_candidate "$HOST"
    done
  fi

  for INDEX_URL in $PIP_INDEX_CANDIDATES; do
    case "$INDEX_URL" in
      http://*)
        HAS_HTTP_PIP_INDEX=1
        append_pip_trusted_host_candidate "$(pip_index_host "$INDEX_URL")"
        ;;
    esac
  done

  if [ "$HAS_HTTP_PIP_INDEX" -eq 1 ]; then
    for HOST in $PIP_TRUSTED_HOSTS_DEFAULT; do
      append_pip_trusted_host_candidate "$HOST"
    done
  fi
}

build_pip_trusted_host_args() {
  build_pip_trusted_host_candidates
  PIP_TRUSTED_HOST_ARGS=""
  for HOST in $PIP_TRUSTED_HOST_CANDIDATES; do
    PIP_TRUSTED_HOST_ARGS="$PIP_TRUSTED_HOST_ARGS --trusted-host $HOST"
  done
}

print_pip_index_candidates() {
  build_pip_index_candidates
  echo "[*] pip index fallback order: $PIP_INDEX_CANDIDATES"
  build_pip_trusted_host_candidates
  if [ -n "${PIP_TRUSTED_HOST_CANDIDATES:-}" ]; then
    echo "[*] pip trusted-host fallback: $PIP_TRUSTED_HOST_CANDIDATES"
  fi
}

ensure_opkg_bin() {
  if [ -n "${OPKG_BIN:-}" ] && [ -x "$OPKG_BIN" ]; then
    return 0
  fi

  if command -v opkg >/dev/null 2>&1; then
    OPKG_BIN="$(command -v opkg)"
    return 0
  fi

  if [ -x "/opt/bin/opkg" ]; then
    OPKG_BIN="/opt/bin/opkg"
    return 0
  fi

  return 1
}

repair_pip_ca() {
  # opkg may target a newer Python: repair certifi for the interpreter we actually run.
  if ! python_ssl_available; then
    return 0
  fi
  "$PYTHON_BIN" - <<'PY'
import os
import ssl
import tempfile
from pathlib import Path
from pip._vendor import certifi

target = Path(certifi.where())
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
if target.is_file():
    context.load_verify_locations(str(target))
else:
    source = ssl.get_default_verify_paths().cafile
    if not source:
        raise RuntimeError("Не найден системный файл CA для восстановления pip")
    context.load_verify_locations(source)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
            temporary = output.name
            output.write(Path(source).read_bytes())
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
        print("[*] Файл CA рабочего pip восстановлен из системного хранилища.")
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
PY
}

repair_python3_pip_package() {
  REPAIR_REASON="$1"

  if [ "${PIP_REPAIR_ATTEMPTED:-0}" -eq 1 ]; then
    echo "[!] Ремонт python3-pip уже выполнялся, повторно не запускаю."
    return 1
  fi
  PIP_REPAIR_ATTEMPTED=1

  # A valid existing CA alone does not repair a broken pip/truststore module.
  if "$PYTHON_BIN" -m pip --version >/dev/null 2>&1 && PIP_CA_REPAIR="$(repair_pip_ca)" && [ -n "$PIP_CA_REPAIR" ]; then
    echo "$PIP_CA_REPAIR"
    echo "[*] Рабочий pip и его сертификаты проверены для $PYTHON_BIN."
    return 0
  fi

  if ! ensure_opkg_bin; then
    echo "[!] Не найден opkg для автоматического ремонта python3-pip."
    return 1
  fi

  echo "[!] python3-pip выглядит поврежденным: $REPAIR_REASON"
  echo "[*] Автоматический ремонт: opkg remove python3-pip -> opkg update -> opkg install python3-pip..."
  "$OPKG_BIN" remove python3-pip >/dev/null 2>&1 || true
  provision_opkg_update >/dev/null 2>&1 || true
  if ! provision_opkg install python3-pip; then
    echo "[!] Не удалось переустановить python3-pip через opkg."
    return 1
  fi

  if ! "$PYTHON_BIN" -m pip --version >/dev/null 2>&1 || ! repair_pip_ca; then
    echo "[!] python3-pip переустановлен, но рабочий pip или его сертификаты недоступны из $PYTHON_BIN."
    return 1
  fi

  echo "[*] python3-pip успешно восстановлен."
  return 0
}

pip_failure_needs_repair() {
  PIP_ERROR_LOG="$1"
  [ -f "$PIP_ERROR_LOG" ] || return 1

  # Entware can keep stale pip files after Python package upgrades. In that
  # state `pip --version` may work, but every network install crashes while
  # building the SSL truststore/certifi context.
  grep -Fq "load_verify_locations(certifi.where())" "$PIP_ERROR_LOG" && return 0
  grep -Fq "/pip/_vendor/truststore/" "$PIP_ERROR_LOG" && return 0
  grep -Fq "No module named 'pip'" "$PIP_ERROR_LOG" && return 0
  grep -Fq 'No module named "pip"' "$PIP_ERROR_LOG" && return 0
  return 1
}

pip_install_with_fallback() {
  PHASE="$1"
  shift

  build_pip_index_candidates
  if [ -z "${PIP_INDEX_CANDIDATES:-}" ]; then
    echo "[!] [$PHASE] Не задан ни один pip index URL."
    return 1
  fi

  LAST_STATUS=1
  build_pip_trusted_host_args
  for INDEX_URL in $PIP_INDEX_CANDIDATES; do
    [ -n "$INDEX_URL" ] || continue

    echo "[*] [$PHASE] pip install через индекс: $INDEX_URL"
    PIP_LOG="${TMPDIR:-/tmp}/xkeen-pip-$PHASE-$$.log"
    rm -f "$PIP_LOG" 2>/dev/null || true

    if "$PYTHON_BIN" -m pip install \
      --upgrade \
      --no-cache-dir \
      --index-url "$INDEX_URL" \
      $PIP_TRUSTED_HOST_ARGS \
      --default-timeout "${XKEEN_PIP_TIMEOUT:-60}" \
      "$@" >"$PIP_LOG" 2>&1; then
      cat "$PIP_LOG"
      rm -f "$PIP_LOG" 2>/dev/null || true
      echo "[*] [$PHASE] pip install успешно через: $INDEX_URL"
      return 0
    else
      LAST_STATUS=$?
    fi

    cat "$PIP_LOG"
    if pip_failure_needs_repair "$PIP_LOG"; then
      if repair_python3_pip_package "pip падает при SSL truststore/certifi или модуль pip поврежден"; then
        echo "[*] [$PHASE] Повторяю pip install после ремонта python3-pip: $INDEX_URL"
        rm -f "$PIP_LOG" 2>/dev/null || true
        if "$PYTHON_BIN" -m pip install \
          --upgrade \
          --no-cache-dir \
          --index-url "$INDEX_URL" \
          $PIP_TRUSTED_HOST_ARGS \
          --default-timeout "${XKEEN_PIP_TIMEOUT:-60}" \
          "$@" >"$PIP_LOG" 2>&1; then
          cat "$PIP_LOG"
          rm -f "$PIP_LOG" 2>/dev/null || true
          echo "[*] [$PHASE] pip install успешно через: $INDEX_URL"
          return 0
        else
          LAST_STATUS=$?
          cat "$PIP_LOG"
        fi
      fi
    fi

    rm -f "$PIP_LOG" 2>/dev/null || true
    echo "[!] [$PHASE] pip install не удался через: $INDEX_URL"
  done

  return "$LAST_STATUS"
}

# Битую распаковку колеса не видно ни в `pip list`, ни в `pip check`: метаданные
# целы, pip считает пакет установленным и на `pip install` отвечает «Requirement
# already satisfied». Падает только импорт. Отличаем «не установлен» от
# «установлен криво» — лечится это по-разному.
python_module_installed_but_broken() {
  MOD="$1"
  PKG="$2"

  "$PYTHON_BIN" -c "import $MOD" >/dev/null 2>&1 && return 1
  "$PYTHON_BIN" -m pip show "$PKG" >/dev/null 2>&1 || return 1
  return 0
}

# Сверяет файлы пакета с его dist-info/RECORD и называет потерянные файлы.
# Именно так ловится обрезанное при распаковке имя .so.
verify_python_package_files() {
  INTEGRITY_CHECKER=""
  for CANDIDATE in "$SRC_DIR/scripts/check_pydeps_integrity.py" "$UI_DIR/scripts/check_pydeps_integrity.py"; do
    if [ -f "$CANDIDATE" ]; then
      INTEGRITY_CHECKER="$CANDIDATE"
      break
    fi
  done

  [ -n "$INTEGRITY_CHECKER" ] || return 0

  "$PYTHON_BIN" "$INTEGRITY_CHECKER" "$@" 2>&1 || return 1
  return 0
}

# --- Что из Python поставила сама панель ---------------------------------------
# Чистое удаление панели убирает и библиотеки, которые она принесла, — но только
# их: то, что стояло на роутере до панели или пришло пакетом Entware, не её.
# Поэтому до и после установки снимается список пакетов pip, а разница
# дописывается в файл в каталоге панели.

provision_pip_names() {
  # Имена пакетов pip, по одному в строке, в нижнем регистре.
  "$PYTHON_BIN" -m pip list --format=freeze --disable-pip-version-check 2>/dev/null \
    | sed 's/[=@ ].*$//' | tr 'A-Z_' 'a-z-' | grep -E '^[a-z0-9][a-z0-9.-]*$' | sort -u
}

provision_entware_python_names() {
  # Библиотеки, пришедшие пакетами Entware (python3-foo -> foo): их ставил opkg.
  { opkg list-installed 2>/dev/null || true; } \
    | sed -n 's/^python3-\([A-Za-z0-9._-]*\).*$/\1/p' | tr 'A-Z_' 'a-z-' | sort -u
}

provision_pip_record_begin() {
  PROVISION_PIP_BEFORE="${TMPDIR:-/tmp}/xkeen-pip-before-$$"
  provision_pip_names > "$PROVISION_PIP_BEFORE" 2>/dev/null || : > "$PROVISION_PIP_BEFORE"
}

provision_pip_record_end() {
  [ -n "${PROVISION_PIP_BEFORE:-}" ] && [ -f "$PROVISION_PIP_BEFORE" ] || return 0
  _pp_record="${XKEEN_UI_PIP_RECORD:-$UI_DIR/var/pip-installed-by-panel.txt}"
  _pp_skip="${TMPDIR:-/tmp}/xkeen-pip-skip-$$"
  {
    cat "$PROVISION_PIP_BEFORE"
    provision_entware_python_names
    # Сам pip и его спутники принадлежат пакету Entware python3-pip.
    printf '%s\n' pip setuptools wheel
    [ -f "$_pp_record" ] && cat "$_pp_record"
  } 2>/dev/null | sort -u > "$_pp_skip"
  _pp_new="$(provision_pip_names | grep -vxF -f "$_pp_skip" || true)"
  if [ -n "$_pp_new" ]; then
    mkdir -p "$(dirname "$_pp_record")" 2>/dev/null || true
    printf '%s\n' "$_pp_new" >> "$_pp_record" 2>/dev/null || true
    echo "[*] Библиотеки Python, поставленные панелью, записаны в $_pp_record"
  fi
  rm -f "$PROVISION_PIP_BEFORE" "$_pp_skip" 2>/dev/null || true
  PROVISION_PIP_BEFORE=""
}

provision_python_libs_check() {
  # Что из нужного уже есть: выставляет NEED_FLASK, NEED_CRYPTOGRAPHY, NEED_GEVENT, NEED_PYYAML.

  echo "[*] Проверяю наличие Flask/cryptography/gevent/PyYAML для Python3..."

  # Flask и cryptography обязательны; gevent/geventwebsocket и PyYAML опциональны.

  NEED_FLASK=0
  NEED_CRYPTOGRAPHY=0
  NEED_GEVENT=0
  NEED_PYYAML=0

  # Проверяем flask
  if ! "$PYTHON_BIN" -c "import flask" >/dev/null 2>&1; then
    NEED_FLASK=1
  fi

  # Проверяем cryptography: она образует fail-closed trust boundary каталога модулей.
  if ! "$PYTHON_BIN" -c "import cryptography" >/dev/null 2>&1; then
    NEED_CRYPTOGRAPHY=1
  fi

  if ! "$PYTHON_BIN" -c "import yaml" >/dev/null 2>&1; then
    NEED_PYYAML=1
  fi

  # Проверяем gevent и geventwebsocket (только если архитектура позволяет).
  if [ "$WANT_GEVENT" -eq 1 ]; then
    for MOD in gevent geventwebsocket; do
      if ! "$PYTHON_BIN" -c "import $MOD" >/dev/null 2>&1; then
        verify_python_package_files --repair gevent gevent-websocket || true
        if ! "$PYTHON_BIN" -c "import $MOD" >/dev/null 2>&1; then
          NEED_GEVENT=1
          break
        fi
      fi
    done
  else
    echo "[*] Архитектура $ARCH: пропускаю установку gevent/gevent-websocket, будет использован HTTP-пулинг."
  fi
}

provision_optional_pyyaml() {
  [ "$NEED_PYYAML" -eq 1 ] || return 0

  echo "[*] PyYAML не найден. Пытаюсь установить его для работы с YAML Mihomo..."
  if [ "${PROVISION_OPKG_OFFLINE:-0}" -eq 0 ]; then
    if command -v opkg >/dev/null 2>&1; then
      OPKG_BIN="$(command -v opkg)"
    elif [ -x /opt/bin/opkg ]; then
      OPKG_BIN=/opt/bin/opkg
    fi
    if [ -n "${OPKG_BIN:-}" ] && provision_opkg install python3-yaml && "$PYTHON_BIN" -c "import yaml" >/dev/null 2>&1; then
      echo "[*] PyYAML установлен пакетом Entware python3-yaml."
      return 0
    fi
  fi

  if "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
    provision_pip_record_begin
    pip_install_with_fallback "pyyaml" 'PyYAML>=6,<7' || true
    provision_pip_record_end || true
    if "$PYTHON_BIN" -c "import yaml" >/dev/null 2>&1; then
      echo "[*] PyYAML установлен через pip."
      return 0
    fi
  fi

  echo "[!] PyYAML недоступен; импорт узлов Mihomo продолжит работу через встроенный fallback."
  return 0
}

provision_python_libs_install() {
  # Доставить недостающее и проверить итог. Ненулевой код — панель не
  # запустится; причина в PROVISION_ERROR. WS_VERDICT говорит, есть ли gevent.
  PROVISION_ERROR=""
  PROVISION_OPKG_OFFLINE=0
  if [ "$NEED_FLASK" -eq 1 ] || [ "$NEED_CRYPTOGRAPHY" -eq 1 ] || [ "$NEED_GEVENT" -eq 1 ]; then
    echo "[*] Flask, cryptography и/или gevent не найдены. Пытаюсь установить зависимости через Entware и pip..."

    if command -v opkg >/dev/null 2>&1; then
      OPKG_BIN="$(command -v opkg)"
    elif [ -x "/opt/bin/opkg" ]; then
      OPKG_BIN="/opt/bin/opkg"
    else
      echo "[!] Не найден пакетный менеджер opkg Entware."
      echo "    Поставь зависимости вручную:"
      echo "      opkg update && opkg install python3 python3-pip python3-cryptography"
      echo "      export XKEEN_PIP_INDEX_URL=${XKEEN_PIP_INDEX_URL:-$PIP_FALLBACK_INDEX_DEFAULT}"
      echo "      export XKEEN_GEVENT_PIP_SPEC=${XKEEN_GEVENT_PIP_SPEC:-$GEVENT_PIP_SPEC}"
      if [ "$WANT_GEVENT" -eq 1 ]; then
        echo "      $PYTHON_BIN -m pip install --upgrade --index-url \"\$XKEEN_PIP_INDEX_URL\" pip setuptools wheel"
      echo "      $PYTHON_BIN -m pip install --upgrade --index-url \"\$XKEEN_PIP_INDEX_URL\" flask cryptography"
        echo "      $PYTHON_BIN -m pip install --upgrade --index-url \"\$XKEEN_PIP_INDEX_URL\" \"\$XKEEN_GEVENT_PIP_SPEC\" gevent-websocket"
      else
        echo "      $PYTHON_BIN -m pip install --upgrade --index-url \"\$XKEEN_PIP_INDEX_URL\" pip setuptools wheel"
        echo "      $PYTHON_BIN -m pip install --upgrade --index-url \"\$XKEEN_PIP_INDEX_URL\" flask cryptography"
      fi
      echo "    После этого запусти установщик ещё раз."
      provision_fail "Не найден Entware (opkg), необходимый для Python-зависимостей."
      return 1
    fi

    if ! provision_opkg_update; then
      echo "[!] Не удалось выполнить 'opkg update' при установке зависимостей."
      # Недоступный Entware — не конец: то, чего не хватает, можно взять через
      # pip, если он уже есть. Тогда у opkg дальше ничего не просим.
      if "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
        echo "[*] Entware недоступен, но pip работает: ставлю библиотеки через pip."
        PROVISION_OPKG_OFFLINE=1
      else
        provision_fail "Источник пакетов Entware не отвечает, а pip на роутере не установлен. Проверьте интернет-соединение и адрес источника в /opt/etc/opkg.conf."
        return 1
      fi
    fi

    if [ "$PROVISION_OPKG_OFFLINE" -eq 0 ] && ! provision_opkg install python3 python3-pip; then
      echo "[!] Установка python3 и python3-pip через opkg завершилась с ошибкой."
      provision_fail "Не удалось установить python3-pip через Entware."
      return 1
    fi

    # Auto-repair python3-pip if an Entware update left it structurally broken.
    if ! "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
      if ! repair_python3_pip_package "pip --version failed after Entware package install"; then
        echo "[!] Не удалось автоматически восстановить python3-pip."
        echo "    Выполни вручную и запусти установщик ещё раз:"
        echo "      opkg remove python3-pip && opkg update && opkg install python3-pip"
        provision_fail "Python pip повреждён и не восстановился автоматически."
        return 1
      fi
    fi

    print_pip_index_candidates
    provision_pip_record_begin

    if ! pip_install_with_fallback "bootstrap" pip setuptools wheel; then
      echo "[!] Не удалось обновить pip/setuptools/wheel через доступные индексы."
      echo "    Продолжаю установку с текущим pip."
    fi

    if [ "$NEED_FLASK" -eq 1 ]; then
      if ! pip_install_with_fallback "flask" flask; then
        echo "[!] Не удалось установить Flask через доступные pip-индексы."
        echo "    Можно повторить установку с зеркалом вручную, например:"
        echo "      XKEEN_PIP_INDEX_URL=$PIP_FALLBACK_INDEX_DEFAULT sh install.sh"
        provision_fail "Не удалось загрузить Flask. Проверьте интернет-соединение или pip-зеркало."
        return 1
      fi
    else
      echo "[*] Flask уже доступен из $PYTHON_BIN, отдельная pip-установка не требуется."
    fi

    if [ "$NEED_CRYPTOGRAPHY" -eq 1 ]; then
      # Сначала пакет Entware: он собран под каждую архитектуру роутеров. В PyPI
      # готовых сборок cryptography под MIPS нет, и pip пошёл бы собирать её из
      # исходников, для чего на роутере нужен Rust.
      if [ "$PROVISION_OPKG_OFFLINE" -eq 0 ] && provision_opkg install python3-cryptography && "$PYTHON_BIN" -c "import cryptography" >/dev/null 2>&1; then
        echo "[*] cryptography установлена пакетом Entware python3-cryptography."
      elif ! pip_install_with_fallback "cryptography" cryptography; then
        echo "[!] Не удалось установить cryptography ни пакетом Entware, ни через доступные pip-индексы."
        echo "    Без неё каталог модулей нельзя проверить безопасно."
        provision_fail "Не удалось загрузить cryptography. Проверьте интернет-соединение или pip-зеркало."
        return 1
      fi
    else
      echo "[*] cryptography уже доступна из $PYTHON_BIN, отдельная pip-установка не требуется."
    fi

    # pip может не суметь собрать gevent/gevent-websocket на слабых роутерах,
    # поэтому ошибка здесь НЕ фатальная — продолжаем установку без WebSocket.
    if [ "$WANT_GEVENT" -eq 1 ]; then
      if [ -n "$GEVENT_PIN_REASON" ]; then
        echo "[*] Архитектура $ARCH: использую '$GEVENT_PIP_SPEC' ($GEVENT_PIN_REASON)."
      fi

      # Обычный `pip install` тут бесполезен: он ответит «Requirement already
      # satisfied» и ничего не починит.
      if python_module_installed_but_broken gevent gevent ||        python_module_installed_but_broken geventwebsocket gevent-websocket; then
        log_install "[!] gevent числится установленным, но не импортируется — установка повреждена."
        verify_python_package_files gevent gevent-websocket || true
        log_install "[*] Переустанавливаю его принудительно (--force-reinstall)."
        if ! pip_install_with_fallback "gevent-repair" --force-reinstall --no-deps "$GEVENT_PIP_SPEC" gevent-websocket; then
          log_install "[!] Принудительная переустановка gevent/gevent-websocket не удалась."
        fi
      fi

      if ! pip_install_with_fallback "gevent" "$GEVENT_PIP_SPEC" gevent-websocket; then
        echo "[!] Не удалось полностью установить gevent/gevent-websocket через pip."
        echo "    Продолжаю установку, но WebSocket может быть недоступен."
        echo "    При необходимости можно повторить отдельно с зеркалом:"
        echo "      XKEEN_PIP_INDEX_URL=$PIP_FALLBACK_INDEX_DEFAULT XKEEN_GEVENT_PIP_SPEC=$GEVENT_PIP_SPEC $PYTHON_BIN -m pip install --upgrade \"\$XKEEN_GEVENT_PIP_SPEC\" gevent-websocket"
      fi
    fi
    provision_pip_record_end || true
  fi

  # Финальная проверка: flask обязателен
  if ! "$PYTHON_BIN" -c "import flask" >/dev/null 2>&1; then
    echo "[!] Модуль flask по-прежнему не виден из $PYTHON_BIN."
    echo "    Без него панель не запустится. Завершаю установку."
    provision_fail "Flask установлен некорректно, поэтому панель не сможет запуститься."
    return 1
  fi

  if ! "$PYTHON_BIN" -c "import cryptography" >/dev/null 2>&1; then
    echo "[!] Модуль cryptography по-прежнему не виден из $PYTHON_BIN."
    echo "    Без него каталог модулей нельзя проверить безопасно. Завершаю установку."
    provision_fail "cryptography установлен некорректно, поэтому каталог модулей нельзя проверить."
    return 1
  fi

  provision_optional_pyyaml

  # gevent/geventwebsocket — опциональны: предупреждаем, но НЕ падаем.
  # Вердикт запоминаем, чтобы напечатать его в итоге установки — предупреждение
  # посреди вывода никто не читает.
  WS_VERDICT="off"
  WS_VERDICT_REASON="архитектура $ARCH: gevent не устанавливался"
  if [ "$WANT_GEVENT" -eq 1 ]; then
    MISSING_GEVENT=""
    for MOD in gevent geventwebsocket; do
      if ! "$PYTHON_BIN" -c "import $MOD" >/dev/null 2>&1; then
        if [ -z "$MISSING_GEVENT" ]; then
          MISSING_GEVENT="$MOD"
        else
          MISSING_GEVENT="$MISSING_GEVENT $MOD"
        fi
      fi
    done

    if [ -n "$MISSING_GEVENT" ]; then
      WS_VERDICT="off"
      WS_VERDICT_REASON="не импортируются модули: $MISSING_GEVENT"
      echo "[!] Следующие модули gevent недоступны: $MISSING_GEVENT"
      echo "    Продолжаю установку без WebSocket; логи Xray будут отображаться через HTTP-пулинг."
      echo "[*] Проверяю, не повреждена ли распаковка пакетов..."
      verify_python_package_files gevent gevent-websocket || true
    else
      WS_VERDICT="on"
      WS_VERDICT_REASON=""
      echo "[*] Flask и gevent найдены, WebSocket для логов Xray будет использован."
    fi
  else
    echo "[*] gevent/gevent-websocket не устанавливались для архитектуры $ARCH."
    echo "    Логи Xray будут отображаться через HTTP-пулинг."
  fi

  if [ "$WS_VERDICT" = "off" ] && [ "$WANT_GEVENT" -eq 1 ]; then
    echo "[!] Обязательные Python-зависимости доступны; WebSocket не восстановлен."
  else
    echo "[*] Python-зависимости в порядке."
  fi
}

# --- Чья служба --------------------------------------------------------------

is_our_ui_init_script() {
  _path="$1"
  [ -n "$_path" ] || return 1
  [ -f "$_path" ] || return 1

  if grep -q 'XKEEN_UI_INIT_OWNER="umarcheh001/Xkeen-UI"' "$_path" 2>/dev/null; then
    return 0
  fi

  if grep -q 'UI_DIR="/opt/etc/xkeen-ui"' "$_path" 2>/dev/null; then
    if grep -q 'RUN_SERVER="\$UI_DIR/run_server.py"' "$_path" 2>/dev/null || \
       grep -q 'APP_PY="\$UI_DIR/app.py"' "$_path" 2>/dev/null; then
      return 0
    fi
  fi

  return 1
}

# --- gevent: ставить ли и какой -----------------------------------------------

provision_gevent_policy() {
  # Выставляет ARCH, WANT_GEVENT, GEVENT_PIP_SPEC, GEVENT_PIN_REASON.
  ARCH="$(uname -m 2>/dev/null || echo unknown)"
  WANT_GEVENT=1
  GEVENT_PIP_SPEC="${XKEEN_GEVENT_PIP_SPEC:-gevent}"
  GEVENT_PIN_REASON=""
  case "$ARCH" in
    mipsel*|mips*)
      # На слабых MIPS/MIPSEL-роутерах сборка gevent/greenlet часто не проходит.
      # В этом случае панель будет работать через HTTP-пуллинг без gevent.
      WANT_GEVENT=0
      ;;
    aarch64|arm64)
      # Для части Entware/aarch64 устройств gevent 26.x не подбирает совместимый
      # wheel и падает в source-build, где обычно нет C compiler.
      if [ -z "${XKEEN_GEVENT_PIP_SPEC:-}" ]; then
        GEVENT_PIP_SPEC="gevent<26"
        GEVENT_PIN_REASON="совместимость wheel на Entware/aarch64"
      fi
      ;;
  esac
}

# --- Запуск командой ----------------------------------------------------------
# Обновление из панели терминала не имеет и функции по одной не зовёт: оно
# запускает этот файл с командой.
#
#   sh provision_env.sh prepare   до первого изменённого файла: библиотеки.
#                                 Ненулевой код — обновлять нельзя; причина —
#                                 последняя строка, начинающаяся с «[!]».
#   sh provision_env.sh apply     после раскладки файлов: всё, что лежит вне
#                                 каталога панели и должно совпадать с версией.

provision_installed_modules() {
  # Установленные модули через запятую, из install-profile.json.
  tr -d '\n' < "$UI_DIR/install-profile.json" 2>/dev/null \
    | sed -n 's/.*"module_ids"[[:space:]]*:[[:space:]]*\[\([^]]*\)\].*/\1/p' \
    | tr -d '" '
}

provision_has_module() {
  case ",$PROVISION_MODULES," in
    *",$1,"*) return 0 ;;
  esac
  return 1
}

provision_panel_port() {
  # Порт панели: из службы, которая уже стоит, иначе из сохранённых настроек.
  _pp_port="$(sed -n 's/^PANEL_PORT="\([0-9][0-9]*\)".*/\1/p' "$1" 2>/dev/null | head -n 1)"
  if [ -z "$_pp_port" ]; then
    _pp_port="$(sed -n "s/^[[:space:]]*export[[:space:]][[:space:]]*XKEEN_UI_PORT=['\"]\{0,1\}\([0-9][0-9]*\).*/\1/p" "$UI_DIR/devtools.env" 2>/dev/null | tail -n 1)"
  fi
  printf '%s' "$_pp_port"
}

provision_file_manager() {
  # lftp для файлового менеджера. Ненулевой код — доставить не удалось,
  # причина в PROVISION_ERROR: насколько это серьёзно, решает тот, кто вызвал.
  PROVISION_ERROR=""
  echo "[*] Проверяю наличие lftp для файлового менеджера..."
  command -v lftp >/dev/null 2>&1 && return 0

  echo "[*] lftp не найден. Пытаюсь установить lftp через Entware (opkg)..."
  if ! ensure_opkg_bin; then
    echo "    Установи Entware и lftp вручную, затем запусти установщик ещё раз."
    provision_fail "Не найден Entware (opkg), необходимый для файлового менеджера."
    return 1
  fi
  if ! provision_opkg_update; then
    provision_fail "Не удалось обновить пакеты Entware для установки lftp."
    return 1
  fi
  if ! provision_opkg install lftp; then
    provision_fail "Не удалось установить lftp через Entware."
    return 1
  fi
  if ! command -v lftp >/dev/null 2>&1; then
    provision_fail "lftp не найден после установки."
    return 1
  fi
  return 0
}

provision_storage_tools() {
  # USB-операции доступны через прошивку; Entware нужен для разметки и меток.
  _st_missing=""
  command -v blkid >/dev/null 2>&1 || _st_missing="$_st_missing blkid"
  command -v parted >/dev/null 2>&1 || _st_missing="$_st_missing parted"
  command -v tune2fs >/dev/null 2>&1 || _st_missing="$_st_missing tune2fs"
  command -v fatlabel >/dev/null 2>&1 || _st_missing="$_st_missing dosfstools"
  command -v ntfslabel >/dev/null 2>&1 || _st_missing="$_st_missing ntfs-3g-utils"
  [ -n "$_st_missing" ] || return 0

  echo "[*] Устанавливаю утилиты накопителей:$_st_missing"
  if ! ensure_opkg_bin || ! provision_opkg_update; then
    provision_fail "Не удалось подготовить Entware для утилит накопителей:$_st_missing."
    return 1
  fi
  # shellcheck disable=SC2086
  if ! provision_opkg install $_st_missing; then
    provision_fail "Не удалось установить утилиты накопителей:$_st_missing."
    return 1
  fi
  for _st_tool in blkid parted tune2fs fatlabel ntfslabel; do
    if ! command -v "$_st_tool" >/dev/null 2>&1; then
      provision_fail "Утилита $_st_tool не найдена после установки."
      return 1
    fi
  done
  return 0
}

provision_sysmon_utils() {
  # Утилиты для подробного вывода системного монитора. Монитор работает и без
  # них, поэтому любая неудача здесь — только строка в журнале.
  echo "[*] Проверяю утилиты для системного монитора (sysmon)..."

  SYSMON_PKGS=""
  # coreutils-df — для df -h с человекочитаемыми размерами
  command -v df >/dev/null 2>&1 && df -h / >/dev/null 2>&1 || SYSMON_PKGS="$SYSMON_PKGS coreutils-df"
  # procps-ng-free — для free -h --mega (подробная информация об ОЗУ/Swap)
  command -v free >/dev/null 2>&1 && free -h >/dev/null 2>&1 || SYSMON_PKGS="$SYSMON_PKGS procps-ng-free"
  # procps-ng-uptime — для uptime -p (человекочитаемый аптайм)
  command -v uptime >/dev/null 2>&1 && uptime -p >/dev/null 2>&1 || SYSMON_PKGS="$SYSMON_PKGS procps-ng-uptime"

  if [ -z "$SYSMON_PKGS" ]; then
    echo "[*] Утилиты sysmon уже установлены."
    return 0
  fi

  echo "[*] Устанавливаю пакеты для sysmon:$SYSMON_PKGS"
  if ! ensure_opkg_bin; then
    echo "[!] opkg не найден — пропускаю установку пакетов sysmon."
    echo "    Для полного вывода sysmon установи вручную: opkg install$SYSMON_PKGS"
    return 0
  fi
  provision_opkg_update >/dev/null 2>&1 || true
  # shellcheck disable=SC2086
  provision_opkg install $SYSMON_PKGS 2>/dev/null || \
    echo "[!] Не все пакеты sysmon удалось установить (некритично, sysmon будет работать с фолбэками)."
  return 0
}

provision_addons() {
  # Дополнения, которые владелец уже поставил: просмотрщик DAT-файлов и
  # расшифровка подписок. Каждое сверяется с релизом по контрольной сумме
  # и скачивается, только если в релизе оно другое. Не установленное сюда не
  # попадает, а любая неудача — только строка в журнале.
  _pd_tag=""
  [ -n "${XKEEN_UI_TARGET_VERSION:-}" ] && _pd_tag="v$XKEEN_UI_TARGET_VERSION"
  _pd_limit="${XKEEN_UI_ADDON_REFRESH_TIMEOUT:-180}"

  # Установщики берутся из панели, а не из распакованного релиза: там лежат
  # только изменившиеся файлы. Установщик, который сравнивать ещё не умеет,
  # не запускается — он скачал бы дополнение заново при каждом обновлении.
  _pd_script="$UI_DIR/scripts/install_xk_geodat.sh"
  _pd_bin="${XKEEN_GEODAT_BIN:-$UI_DIR/bin/xk-geodat}"
  if provision_has_module engine.xray && [ -f "$_pd_bin" ] && [ -f "$_pd_script" ] \
      && grep -q 'XKEEN_GEODAT_ONLY_IF_CHANGED' "$_pd_script" 2>/dev/null; then
    echo "[*] Сверяю просмотрщик DAT-файлов с релизом..."
    provision_run_limited "$_pd_limit" env XKEEN_GEODAT_BIN="$_pd_bin" XKEEN_GEODAT_INSTALL=1 \
      XKEEN_GEODAT_ONLY_IF_CHANGED=1 XKEEN_GEODAT_TAG="$_pd_tag" sh "$_pd_script" \
      || echo "[*] Просмотрщик DAT-файлов сверить не удалось; обновление продолжается."
  fi

  _pd_script="$UI_DIR/scripts/install_happ_decryptor.py"
  if provision_has_module integration.happ && [ -f "$UI_DIR/bin/happ-decrypt-universal" ] && [ -f "$_pd_script" ] \
      && grep -q -- '--refresh' "$_pd_script" 2>/dev/null; then
    echo "[*] Сверяю расшифровку подписок с релизом..."
    if [ -n "$_pd_tag" ]; then
      provision_run_limited "$_pd_limit" env \
        XKEEN_HAPP_DECRYPTOR_RELEASE_URL="https://github.com/umarcheh001/Xkeen-UI/releases/download/$_pd_tag/" \
        "$PYTHON_BIN" "$_pd_script" --refresh \
        || echo "[*] Расшифровку подписок сверить не удалось; обновление продолжается."
    else
      provision_run_limited "$_pd_limit" "$PYTHON_BIN" "$_pd_script" --refresh \
        || echo "[*] Расшифровку подписок сверить не удалось; обновление продолжается."
    fi
  fi
  return 0
}

provision_cmd_packages() {
  # Пакеты Entware для модуля, который ставится из панели. Модуль встаёт и без
  # них, поэтому команда всегда завершается успешно, а чего не хватило —
  # остаётся в журнале.
  case "${XKEEN_UI_OPERATION_MODULE:-}" in
    tool.files)
      if ! provision_file_manager; then
        echo "[*] lftp для файлового менеджера доставить не удалось; поставить вручную: opkg install lftp"
        # Строка для исполнителя: он запишет её в статус операции, и владелец
        # увидит, чего не хватило, а не только то, что модуль установлен.
        echo "[note] package_missing lftp"
      fi
      if ! provision_storage_tools; then
        for _st_package in $_st_missing; do
          echo "[note] package_missing $_st_package"
        done
      fi
      ;;
  esac
  provision_opkg_cleanup 2>/dev/null || true
  PROVISION_ERROR=""
  return 0
}

provision_cmd_prepare() {
  provision_gevent_policy
  provision_python_libs_check
  provision_python_libs_install || return 1
  provision_wget_ssl || true

  # Пакеты Entware для модулей. Ставятся здесь, а не в `apply`: запрос к
  # источнику пакетов бывает долгим, а у `apply` короткий предел времени и его
  # сбой откатывает обновление. Панель работает и без этих пакетов, поэтому
  # неудача не останавливает обновление — в журнале остаётся, чего не хватило.
  PROVISION_MODULES="$(provision_installed_modules)"
  if provision_has_module tool.files; then
    provision_file_manager || echo "[*] lftp для файлового менеджера доставить не удалось; обновление продолжается."
    provision_storage_tools || echo "[*] Утилиты накопителей доставить не удалось; обновление продолжается."
  fi
  provision_sysmon_utils || true
  provision_opkg_cleanup 2>/dev/null || true
  provision_addons || true
  PROVISION_ERROR=""
  return 0
}

provision_cmd_apply() {
  PROVISION_MODULES="$(provision_installed_modules)"

  provision_command_wrappers
  cleanup_legacy_xray_templates "${XKEEN_UI_LEGACY_XRAY_TEMPLATES_DIR:-/opt/etc/xray/templates}" || true
  provision_drop_tree_bytecode "$UI_DIR" "${XKEEN_UI_PYTHONPYCACHEPREFIX:-/opt/var/cache/xkeen-ui-pycache}" || true
  provision_drop_libs_bytecode /opt/lib "${XKEEN_UI_PYTHONPYCACHEPREFIX:-/opt/var/cache/xkeen-ui-pycache}" || true

  # Шаблоны берутся из каталога панели: новые файлы уже разложены.
  if provision_has_module engine.mihomo && [ -d "$UI_DIR/opt/etc/mihomo/templates" ]; then
    provision_mihomo_templates "$UI_DIR/opt/etc/mihomo/templates" "${XKEEN_UI_MIHOMO_TEMPLATES_DIR:-/opt/etc/mihomo/templates}"
  fi
  if ! provision_has_module engine.mihomo; then
    provision_drop_idle_mihomo_traffic "${XKEEN_UI_STATE_DIR:-$UI_DIR}"
  fi
  provision_drop_retired_updater_files "${XKEEN_UI_UPDATE_DIR:-/opt/var/lib/xkeen-ui/update}"
  if provision_has_module engine.xray; then
    sync_bundled_template_dir "$UI_DIR/opt/etc/xray/templates/routing" "$UI_DIR/templates/routing" "роутинга Xray"
    sync_bundled_template_dir "$UI_DIR/opt/etc/xray/templates/observatory" "$UI_DIR/templates/observatory" "observatory Xray"
    provision_xray_dat_links "${XKEEN_UI_XRAY_DAT_DIR:-/opt/etc/xray/dat}" "${XKEEN_UI_XRAY_BIN_DIR:-/opt/sbin}"
    _pa_configs="${XKEEN_UI_XRAY_CONFIG_DIR:-/opt/etc/xray/configs}"
    for _pa_routing in "$_pa_configs/05_routing.json" "$_pa_configs/05_routing_hys2.json"; do
      provision_routing_compat "$_pa_routing"
    done
  fi

  # Служба автозапуска. Заводит её установщик — он выбирает порт; здесь она
  # только обновляется, и только если это наша служба и её текст изменился.
  _pa_init="${XKEEN_UI_INIT_SCRIPT:-/opt/etc/init.d/S99xkeen-ui-umarcheh001}"
  _pa_template="$UI_DIR/scripts/panel_init.sh"
  if [ -f "$_pa_template" ] && is_our_ui_init_script "$_pa_init"; then
    _pa_port="$(provision_panel_port "$_pa_init")"
    if [ -n "$_pa_port" ]; then
      _pa_wanted="${TMPDIR:-/tmp}/xkeen-init-$$"
      if sed "s/__XKEEN_UI_PORT__/$_pa_port/g" "$_pa_template" > "$_pa_wanted" 2>/dev/null \
          && cmp -s "$_pa_wanted" "$_pa_init"; then
        echo "[*] Служба автозапуска уже соответствует версии."
      else
        echo "[*] Обновляю службу автозапуска $_pa_init..."
        provision_init_script "$_pa_template" "$_pa_init" "$_pa_port" || { rm -f "$_pa_wanted" 2>/dev/null; return 1; }
      fi
      rm -f "$_pa_wanted" 2>/dev/null || true
    else
      echo "[!] Порт панели не определён; служба автозапуска оставлена прежней."
    fi
  fi
}

case "${0##*/}" in
  provision_env.sh)
    [ -n "${XKEEN_ENTWARE_MIRRORS:-}" ] || PROVISION_MIRRORS_FILE="$(dirname "$0")/entware_mirrors.txt"
    case "${1:-}" in
      prepare) provision_cmd_prepare || exit 1 ;;
      apply) provision_cmd_apply || exit 1 ;;
      packages) provision_cmd_packages || exit 1 ;;
      *)
        echo "Использование: sh provision_env.sh {prepare|apply|packages}" >&2
        exit 2
        ;;
    esac
    ;;
esac
