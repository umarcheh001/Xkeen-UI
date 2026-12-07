# Этап 0: база подписок и совместимости

**Дата:** 7 декабря 2026. **База:** `61e66299512caa00a8ebff3a01fd15439bc7c47e`, `pre-release`, `v3.1.2-beta.7`.

Это фиксация существующего поведения перед [планом развития подписок и шаблонов](../README-prizrak-subscriptions-router-plan.md). Production-файлы `xkeen-ui/` не менялись. Кандидат Universal остаётся отдельным примером и не является результатом внедрения этапа 0.

## Артефакты и воспроизведение

| Артефакт | Содержание |
| --- | --- |
| [Синтетические fixtures](../tests/fixtures/subscription-baseline/manifest.json) | 10 файлов, 11 вариантов поведения; ожидаемые результаты текущих parser entry points |
| [Parser baseline](subscription-stage0/parser-baseline.json) | Фактические результаты, SHA-256 fixtures и затронутых sources |
| [Инвентаризация «Узел»](subscription-stage0/node-source-inventory.json) | Текущие DOM ids, API literals, modes, exports, consumers и source hashes |
| [Core compatibility](subscription-stage0/core-compatibility.json) | Вывод валидаторов локальных ядер, официального Mihomo и установленного ядра роутера |
| [custom.yaml baseline](subscription-stage0/custom-template-baseline.json) | Группы, providers, порядок правил и router-owned параметры существующей базы |
| [Сводка проверок](subscription-stage0/validation-summary.json) | Число пройденных проверок, scope и ограничения |
| [Скриншоты](subscription-stage0/screenshots/) | 38 PNG настоящего текущего UI с синтетическими ответами API |
| Измерения UI | [360](subscription-stage0/360-measurements.json), [390](subscription-stage0/390-measurements.json), [768](subscription-stage0/768-measurements.json), [1440](subscription-stage0/1440-measurements.json) |

```powershell
python scripts/capture_subscription_baseline.py --output .tmp/subscription-stage0-parser.json
python scripts/capture_mihomo_import_inventory.py --out .tmp/subscription-stage0-node-inventory.json
python -m pytest -q tests/test_subscription_stage0_baseline.py
python -m pytest -q tests/test_subscription_stage0_baseline.py tests/test_mihomo_profile_subscriptions.py tests/test_mihomo_subscription_providers.py tests/test_subscription_request_profile.py
python -m pytest -q tests/test_mihomo_subscriptions.py tests/test_mihomo_xhttp_support.py tests/test_xray_subscriptions.py tests/test_xray_subscriptions_rollback.py tests/test_module_boundaries.py
python -m pytest -q tests/test_mihomo_node_import.py tests/test_mihomo_node_import_route.py tests/test_mihomo_hwid_routes.py
$env:XKEEN_E2E_PORT = '18438'
npx playwright test --config e2e/subscription_stage0_baseline.config.mjs --reporter=list
npx playwright test e2e/mihomo_profiles_mobile.spec.mjs e2e/mihomo_hwid_modal_layout.spec.mjs --workers=1 --reporter=list
```

Исторические JSON/PNG в `docs/` автоматически не перезаписываются обычными тестами. После осознанного изменения поведения на следующих этапах нужно изменить characterization expectations и описать отличие от этого baseline. Snapshot source hashes — свидетельство исходной версии, не требование навсегда заморозить файлы.

## 1. Текущие пути импорта

| Сценарий | UI → backend | Что получается / когда появляются изменения |
| --- | --- | --- |
| «Узел»: прямой URI | `mihomo_import.js`, browser generator / server parser, `apply_insert` / candidate | Один или несколько proxies; пользователь выбирает группы. Последующая запись/применение — действие существующего config-operation flow |
| «Узел»: URL Xray/URI subscription | `POST /api/mihomo/parse/xray-json`, `convert_subscription_source_text` | Простые логические узлы; структурированные Xray profiles возвращают `requires_full_profile` и не должны сплющиваться |
| «Узел»: URL native provider | `POST /api/mihomo/provider/probe` → provider/static insertion | Provider подключается через `use` или извлечённые proxies. Результат зависит от выбранного назначения и обновляемости |
| Native/companion draft | `POST /api/mihomo/node/import-draft`, `build_mihomo_node_draft` | Полный draft; не считать метод абсолютно чистым: `auto_update_subscriptions` может сохранять регистрацию источника; Amnezia имеет выдачу конфигураций |
| HWID | `mihomo_hwid_sub.js` → HWID fetch/build, `POST /api/mihomo/hwid/apply` | Профиль устройства и User-Agent влияют на ответ. Используются текущие URL/decrypt adapters; отдельное применение нельзя смешивать с обычным preview |
| Полный профиль | `mihomo-profile-menu-btn` / `mihomo-new-profile-btn` / `xkeen:mihomo-profile-wizard` → `PUT /api/mihomo/profiles/<name>` | Создание **неактивного** YAML и metadata расписания; `_prepare` → `_validate` → запись. Ссылка URI-list отклоняется |
| Активация профиля | `POST /api/mihomo/profiles/<name>/activate` | Отдельная операция замены active config и перезапуска. Включение DNS требует отдельного выбора |
| Обновление полного профиля | `POST /api/mihomo/profiles/<name>/subscription/refresh`, scheduler → `refresh` | Conditional fetch, проверка revision, сохранение локальных входов/API; validation, backup и reload с откатом при ошибке |
| Обновление managed nodes | `mihomo_subscriptions.py` + `mihomo_subscription_providers.py` | Provider hot-update для подходящих источников, иначе существующий согласованный путь; уже есть batch/retry/backup |
| Xray subscriptions | `routes/xray_subscriptions.py` → `services/xray_subscriptions.py` | Собственные state/request profile/managed routing и guards сложных конфигураций. Это отдельный путь, не загрузка Mihomo module |
| Конверсия полного Xray в Mihomo | `mihomo_profile_subscriptions._prepare` → `convert_xray_profile` | Перенос используемого графа outbounds/rules; fallback/dialer/простые loopback поддерживаются, часть семантики требует согласия на приближение |

Основные точки повторного использования: fetch/request profile, URL policy/Happ resolver, node parser, full-profile converter, scheduler, provider hot-update, runtime/backups, DNS transaction. Их SHA-256 и актуальные consumers находятся в JSON-артефактах.

Значимые ограничения текущего полного профиля:

- На шаге «Источник → Сохранение» сеть не проверяется; скачивание и проверка начинаются при «Создать профиль». Нет отдельного проверенного preview, который обещает будущий мастер.
- Полный профиль с URL поддерживает User-Agent; это не тождественно полноценному HWID-профилю устройства из отдельного модала. Не переносить валидаторы между разными request contexts.
- При первом сохранении native YAML возвращается как есть; `_local_settings` защищает локальные поля при **refresh**, а не является общим адаптером любого первоначального импорта.
- `_prepare` не доказывает принятие ядром. Полный `create` дополнительно вызывает `_validate`; ограничения описаны ниже отдельно.
- Если пользователь вручную изменил файл управляемого профиля, refresh останавливается с сообщением. Это текущая защита, а не уже реализованный слой собственных правил.

## 2. Синтетическая матрица форматов

Fixtures написаны для этого этапа. Адреса находятся в `example.com`, UUID вымышленный, учётных записей и исходных пользовательских подписок нет. Offline tests запрещают сетевой fetch, запись metadata и вызов live core. На отказавших источниках отдельно проверено отсутствие регистрации/файлов.

| Fixture | Полный профиль: сейчас | Node subscription converter: сейчас | Назначение / ожидаемый выбор |
| --- | --- | --- | --- |
| `uri.txt` | `profile_received_links` | 1 узел, `share-links` | Сейчас «Узел»; впоследствии профиль + выбранный шаблон |
| `uri-base64.txt` | `profile_received_links` | То же после base64 | Эквивалентное содержимое, без другого URL/HWID |
| `native.yaml` | Mihomo, текст без изменения | `not_xray_json` | Полный профиль, исходная маршрутизация |
| `chain-provider.yaml` | Mihomo, текст без изменения | `not_xray_json` | Сохранить `VPN → Exit fallback → exits.override → Entry → proxy` |
| `prizrak-xhttp.yaml` | Native YAML без изменения | `not_xray_json` | Передать ядру, не определять поддержку XHTTP по User-Agent |
| `xray-balancer-loopback.json` | Xray → Mihomo, 0 warnings | 0 узлов, `requires_full_profile` | Полный converter сохраняет dialer и fallback через простое loopback-rule |
| `xray-leastload.json` | `ApproximateProfileRequired` | 0 узлов, `requires_full_profile` | Показать возможность нативного YAML или согласия на приближение |
| Тот же JSON с согласованием | `url-test`, 1 warning | Node extractor по-прежнему не сплющивает | Не называть url-test точным leastLoad |
| `routing.json` | `profile_format_unknown` | Низкоуровнево 0 узлов / 0 skipped, `xray-json` | **Пробел:** обычный JSON не должен считаться успешно импортированной подпиской. Результат функции не доказывает успешный endpoint/import |
| `age-envelope.txt` | `profile_format_unknown` | `not_xray_json` | Предстоит распознавание envelope; fixture намеренно невалиден для AGE decrypt |
| `provider-error.html` | `profile_format_unknown` | `not_xray_json` | Предстоит отдельная ошибка провайдера, без пустого успешного профиля |

Полные Xray fixtures содержат observatory/burstObservatory, необходимые исходному Xray для проверки зависимостей балансировщика. Это не fixtures только для конвертера: исходные JSON дополнительно проходят `xray run -test`.

Обязательные guards последующих этапов: сохранение provider override и вложенных групп; сохранение dialer/loopback/fallback; явное согласование leastLoad; отказ без записи на неподдерживаемом источнике. Тесты структуры проверяют эти связи отдельно от количества узлов.

## 3. Совместимость с установленными ядрами

| Проверка | Фактический результат |
| --- | --- |
| Официальный Mihomo `v1.19.24`, Windows amd64 | `native.yaml`, `chain-provider.yaml`, `prizrak-xhttp.yaml`: `-t` exit 0 |
| Роутер, `aarch64`, установленный `v1.19.34-r4` | Те же три файла: `-t` exit 0; временный каталог удалён |
| Локальный Xray `26.3.27`, Windows amd64 | Оба полных Xray JSON: `run -test`, exit 0, `Configuration OK` |
| Контроль неизвестного proxy leaf в официальном Mihomo | `stage0-unknown-leaf: true` тоже принят, exit 0 |

Официальная Windows-сборка загружена из [релиза MetaCubeX/mihomo v1.19.24](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.24). SHA-256 ZIP проверен по GitHub asset digest: `28bf487d34d35d5b798bbd44fddd6cd4e6b5dc43eea692357d12094a56bc06d3`. Архив/EXE не добавлены в репозиторий.

Последняя строка — принципиальная граница вывода: **успешный `-t` не является детектором поддержки каждого расширения**. Нужны точная сборка/доказанная capability и при необходимости handshake. Нельзя автоматически объявлять XHTTP, `udp-443`, ML-DSA или `mux.cool` рабочими только из-за принятого YAML. В исследовании не доказывалось, что штатный Mihomo игнорирует именно XHTTP; доказано принятие неизвестного leaf.

Версия роутера печатается как `Mihomo Meta v1.19.34-r4`; принадлежность к форку нельзя определять только по слову Meta. Сведения о Prizrak-расширениях уже есть в [prizrak-core.md](prizrak-core.md), но индивидуальный протокольный smoke для них остаётся отдельной задачей. Нативная библиотека Android APK не подменяет установленное Entware-ядро.

Проверка роутера ограничена версиями и `-t` в отдельном временном каталоге. Активный config, subscriptions state, DNS, controller, PID и сервисы не переключались. Запросы к реальным провайдерам, pings серверов и новые DNS-сценарии не выполнялись.

## 4. Baseline UI

Chromium Playwright 1.59.1, disposable local Flask server. На 360/390 включены touch/isMobile, на 768/1440 — desktop context. Ответы profiles/backups/config и обе попытки сохранения мастера синтетические, первая возвращает approximation error, вторая — success с DNS. Любой незамоканный API mutation блокируется; read-only POST `/api/routing/dat/stat` тоже замокан. В успешных capture `blocked: []`, по два mock PUT на viewport, реальных сохранений/активаций нет.

| Состояние | 360 | 390 | 768 | 1440 |
| --- | --- | --- | --- | --- |
| Мастер: источник | [PNG](subscription-stage0/screenshots/360-source.png) | [PNG](subscription-stage0/screenshots/390-source.png) | [PNG](subscription-stage0/screenshots/768-source.png) | [PNG](subscription-stage0/screenshots/1440-source.png) |
| Обязательное поле | [PNG](subscription-stage0/screenshots/360-required-error.png) | [PNG](subscription-stage0/screenshots/390-required-error.png) | [PNG](subscription-stage0/screenshots/768-required-error.png) | [PNG](subscription-stage0/screenshots/1440-required-error.png) |
| Свой User-Agent / advanced | [PNG](subscription-stage0/screenshots/360-advanced.png) | [PNG](subscription-stage0/screenshots/390-advanced.png) | [PNG](subscription-stage0/screenshots/768-advanced.png) | [PNG](subscription-stage0/screenshots/1440-advanced.png) |
| Сохранение | [PNG](subscription-stage0/screenshots/360-save.png) | [PNG](subscription-stage0/screenshots/390-save.png) | [PNG](subscription-stage0/screenshots/768-save.png) | [PNG](subscription-stage0/screenshots/1440-save.png) |
| Ошибка конверсии + исправление | [PNG](subscription-stage0/screenshots/360-conversion-error.png) | [PNG](subscription-stage0/screenshots/390-conversion-error.png) | [PNG](subscription-stage0/screenshots/768-conversion-error.png) | [PNG](subscription-stage0/screenshots/1440-conversion-error.png) |
| Сохранён / предложение DNS | [PNG](subscription-stage0/screenshots/360-done-dns.png) | [PNG](subscription-stage0/screenshots/390-done-dns.png) | [PNG](subscription-stage0/screenshots/768-done-dns.png) | [PNG](subscription-stage0/screenshots/1440-done-dns.png) |
| Профили / длинное имя | [PNG](subscription-stage0/screenshots/360-profiles-long-name.png) | [PNG](subscription-stage0/screenshots/390-profiles-long-name.png) | [PNG](subscription-stage0/screenshots/768-profiles-long-name.png) | [PNG](subscription-stage0/screenshots/1440-profiles-long-name.png) |
| Точка входа «Узел» | [PNG](subscription-stage0/screenshots/360-node-source.png) | [PNG](subscription-stage0/screenshots/390-node-source.png) | [PNG](subscription-stage0/screenshots/768-node-source.png) | [PNG](subscription-stage0/screenshots/1440-node-source.png) |
| Точка входа HWID | [PNG](subscription-stage0/screenshots/360-hwid-source.png) | [PNG](subscription-stage0/screenshots/390-hwid-source.png) | [PNG](subscription-stage0/screenshots/768-hwid-source.png) | [PNG](subscription-stage0/screenshots/1440-hwid-source.png) |

Short viewport с фокусом на URL: [360×440](subscription-stage0/screenshots/360-short-viewport-focused.png), [390×440](subscription-stage0/screenshots/390-short-viewport-focused.png). Это **замена измерения геометрии при уменьшенной высоте**, не снимок реальной Android/iOS клавиатуры. Реальные IME, Safari и hardware back остаются в будущей мобильной приёмке.

Измеряются bounds, page/modal overflow, scrollHeight/clientHeight, focused id и размер close. Исходный desktop-редактор в disposable server пустой; capture не выдаётся за снимок рабочего пользовательского профиля. Показанные крупные пустоты редактора — часть этой precondition, а не ретушь интерфейса.

Результат: горизонтального переполнения на измеренных поверхностях нет, close мастера — 32×32 CSS px. Это baseline, не утверждение, что все состояния панели идеальны. Позднее нужно сравнить новый мастер с теми же fixtures и размерами.

## 5. Зафиксированный custom.yaml

Текущий файл: 17 групп, 41 rule-provider, 32 правила. Есть глобальные `adlist → REJECT` и `quic@inline → REJECT` в начале; отдельные сервисы раньше общего re-filter; завершение — `MATCH,DIRECT`. DNS и TUN в нём отсутствуют. Входы: redir 5000, tproxy 5001, mark 255; API: `0.0.0.0:9090` с user-managed настройкой, что требует отдельной адаптации Universal, а не незаметной правки active config.

Дополнительные guards для будущей замены:

- Порядок YouTube/Discord/Telegram/Meta и общего списка; `no-resolve` у соответствующих IP-правил.
- `PASS` в CDN/Google/GitHub — продолжение последующих правил, не синоним DIRECT. Замена на DIRECT меняет маршрутизацию.
- Сохранённые selections привязаны к именам групп. Массовое переименование требует миграции.
- `router_custom` — нормализованный путь к этой базе; alias `router` нормализуется в `router_zkeen`, несмотря на отдельную строку в DEFAULT_TEMPLATES. Не менять alias случайно при добавлении нового шаблона.
- У генератора уже есть группы пакетов и правила удаления неиспользуемых providers; не дублировать их новым независимым DSL.

Исторический commit последней правки bundled `custom.yaml`: `9913bc02af96a1159bb2242d0508c7798fcdfb7c` от 28 августа 2026, `Use user-managed Clash API settings in Mihomo templates`. Это provenance файла внутри панели, а не доказательство авторства всех его внешних списков.

## 6. Происхождение и использование шаблонов

| Материал | Происхождение / зафиксировано | Условия для следующих этапов |
| --- | --- | --- |
| Наш `custom.yaml` | Bundled файл и git history; ссылки на MetaCubeX, zxc-rv и Legiz сохранены в snapshot | Изменять собственную сборку отдельно от пользовательских копий; авторство внешних данных не присваивать |
| Xkeen Router Universal v0.1 | Собственный кандидат `docs/examples/`, основанный на обсуждённой структуре нашего custom | Не подключён и не заменяет текущий template по умолчанию |
| Ultimate by Davoyan | `remnawave/templates/by-davoyan/subscription-templates/ultimate-mihomo-ru.yaml`; blob `b32ec262e5c769bd77edfd077c2fc4ec0d874d7a` | На 07.12 GitHub `licenseInfo=null`, root/by-davoyan не содержат LICENSE. Права на распространение целой копии в панели **не подтверждены** |
| RU-Bundle by Legiz | `remnawave/templates/by-legiz/subscription-templates/mihomo-ru-bundle.yaml`; blob `a88277a7d7d66d482a3ec290fab61ab24d4bc07c` | На 07.12 GitHub `licenseInfo=null`, root/by-legiz не содержат LICENSE. Те же ограничения на bundling |
| Шаблоны внутри APK | Имена, URL, interval и SHA-256 уже сохранены в главном плане | Не копировать APK/assets/native-код в нашу поставку; для совместимости писать свои fixtures и реализацию публичного формата |

Неустановленная лицензия — зарегистрированный вопрос перед будущим bundling сторонних копий, а не препятствие для этого исследования, собственного шаблона и тестирования формата. Для внешних rule-set/иконок условия проверяются отдельно перед их перераспространением.

## 7. Проверки и завершение

Выполнены characterization и релевантные существующие regression suites. Полный repository/E2E release gate не является проверкой этапа 0; вместо него выполняются конкретные тесты подписок, импорта, rollback, границ модулей и мастера.

- 11 offline format cases и guards структуры/отказа без записи — новый `test_subscription_stage0_baseline.py`.
- Profile/provider/request-profile + новый baseline: **47 passed**; Xray subscriptions/rollback, Mihomo subscriptions/XHTTP/module boundaries: **258 passed**; node importer/routes/HWID routes: **87 passed**. Итого **392 разных Python-теста**. После дополнения Xray fixtures observatory-блоками ещё раз выполнены baseline/profile cases: **28 passed** (входят в предыдущие числа).
- Мастер/профили и HWID layout: **8 passed**. Ещё **4 passed** opt-in capture cases на заданных viewport; 38 PNG, синтетические API responses.
- Native/chain/XHTTP — validator-only на официальном Mihomo и установленном ядре роутера; Xray originals — validator-only локально.

**Этап 0 завершён:** база кода, formats и UI зафиксирована; опасные потери структуры имеют regression guards; источник нашего шаблона выбран. Следующий разрешённый объём работ определяется отдельно этапом 1 — общий fetch/описание источника. Ограничения этого отчёта не следует считать реализованными будущими функциями.

Не проверены реальные подписки провайдеров, новые runtime transport handshakes, новый DNS/перехват на LAN, Android APK в работе и настоящая экранная клавиатура. Этап 0 не меняет рабочую сеть и не обещает устранение недоступности серверов.
