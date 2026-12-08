# Как отдавать готовый профиль для Xkeen UI

Для импорта профиля на роутер опубликуйте прямую HTTPS-ссылку на **полный Mihomo YAML**. Xkeen UI распознаёт такой ответ по содержимому. Пользователь проверяет и сохраняет профиль в панели, затем отдельно активирует его.

| Ответ подписки | Действие в Xkeen UI |
| --- | --- |
| Полный Mihomo YAML с узлами или `proxy-providers`, группами и правилами | **Импорт в Mihomo** → **Продолжить** → проверить и сохранить → **Активировать** |
| Полная подписка Xray JSON с `outbounds`, один объект или массив профилей | **Шаблоны роутинга** → **Показать правила Xray** → выбрать профиль → **Править JSON** при необходимости → **Проверить и применить**. В **Подписках Xray** профиль также можно скачать или открыть по кнопке **Открыть профиль Xray…**. |
| `routing` Xray по отдельному URL или в профиле Xray JSON | **Шаблоны роутинга** → **Внешняя маршрутизация** → **Показать правила Xray** → **В редактор** → проверить и сохранить в редакторе. |
| Список узлов или URI, в том числе в Base64 | **Импорт в Mihomo** соберёт профиль с выбранным шаблоном. **Подписки Xray** импортируют выходы. |

Импорт полного профиля Mihomo по ссылке сохраняет локальные параметры входов и контроллера, если они заданы на роутере. При стандартном импорте мастер использует группы, правила и DNS провайдера. Пользователь может выбрать другой шаблон и настроить DNS на роутере отдельно.

В режиме **Полный профиль Xray** панель может применить `outbounds`, `routing`, `dns`, `observatory`, `burstObservatory`, `reverse` и `fakedns` из ответа. Локальные входы, API и настройки самого роутера наследуются из действующей конфигурации. Перед перезапуском панель показывает список меняющихся секций и файлов. Режим **Только маршрутизация** переносит `routing` в редактор. Согласуйте `outboundTag`, `inboundTag` и селекторы балансировщиков с выбранным режимом и локальными входами.

## Remnawave

1. В **Subscription Templates** создайте или выберите шаблон типа **Mihomo**. Опишите группы, `rules`, при необходимости `rule-providers` и DNS. Для автоматического наполнения группы используйте `remnawave.include-proxies: true` в её определении. Remnawave добавит узлы подписчика в выдачу и обработает служебные поля при генерации YAML. [Генератор Mihomo](https://github.com/remnawave/backend/blob/6853666801d6d1925b6aec55824106100485777a/src/modules/subscription-template/generators/mihomo.generator.service.ts#L564-L683)
2. Выдавайте URL с явным типом `/sub/<shortUuid>/mihomo`, например `https://sub.example.net/sub/DEMO_ID/mihomo`. Если у подписки настроен другой публичный префикс, используйте его. Если шаблон выбирается через **Subscription Response Rules**, проверьте, что запрос к этому URL выбирает нужный шаблон. [Маршрут с типом клиента](https://github.com/remnawave/backend/blob/6853666801d6d1925b6aec55824106100485777a/src/modules/subscription/controllers/subscription.controller.ts#L108-L127), [типы выдачи](https://github.com/remnawave/backend/blob/6853666801d6d1925b6aec55824106100485777a/libs/contract/constants/subscription-template/template-type/request-template-type.constant.ts), [выбор шаблона правилами ответа](https://github.com/remnawave/backend/blob/6853666801d6d1925b6aec55824106100485777a/src/modules/subscription-response-rules/middleware/response-rules.middleware.ts#L58-L112)
3. Для пользователей Xray выдайте отдельный URL `/sub/<shortUuid>/json`. В Xray JSON-шаблоне задайте маршрутизацию и стабильные теги. Пользователь сможет просмотреть маршрутизацию в шаблонах Xray или скачать полный JSON. [Тип выдачи Xray JSON](https://github.com/remnawave/backend/blob/6853666801d6d1925b6aec55824106100485777a/libs/contract/constants/subscription-template/template-type/request-template-type.constant.ts)

## 3X-UI

1. В настройках **Subscription** включите выдачу **Clash/Mihomo**. Возьмите готовый Clash URL пользователя. По умолчанию путь имеет вид `/clash/<subId>`, но он настраивается. В сборках с алиасом `/mihomo/<subId>` можно выдать этот URL, если он доступен на вашем сервере. [Регистрация маршрутов выдачи](https://github.com/MHSanaei/3x-ui/blob/73b4c6d00a2abec7ed6cd7dcaf5b5f3931244b9a/internal/sub/controller.go#L368-L405)
2. Если ваша версия поддерживает настройку **Clash Routing**, включите её и задайте правила с нужными группами. Профиль на основе стандартной выдачи уже содержит узлы, группу `PROXY` и правило `MATCH,PROXY`. Проверьте итоговый YAML, поскольку результат зависит от версии и настроек генератора. [Сборка Clash/Mihomo YAML](https://github.com/MHSanaei/3x-ui/blob/73b4c6d00a2abec7ed6cd7dcaf5b5f3931244b9a/internal/sub/clash_service.go#L179-L230)
3. Для Xray включите **JSON subscription** и выдайте готовый JSON URL. Типовой путь — `/json/<subId>`. При оформлении страницы подписки можно вывести `.subClashUrl` и `.subJsonUrl` отдельными кнопками. Поле **Sub Theme Directory** задаёт HTML страницы. [Регистрация JSON-адреса](https://github.com/MHSanaei/3x-ui/blob/73b4c6d00a2abec7ed6cd7dcaf5b5f3931244b9a/internal/sub/controller.go#L368-L385), [переменные HTML-шаблона](https://github.com/MHSanaei/3x-ui/blob/73b4c6d00a2abec7ed6cd7dcaf5b5f3931244b9a/docs/custom-subscription-templates.md#available-variables)

Если в вашей версии 3X-UI нельзя задать нужные группы и правила, отдавайте готовый YAML на отдельном HTTPS-адресе. На стороне провайдера соберите его из узлов подписчика и своей маршрутизации. Для Xray можно так же опубликовать отдельный JSON с `routing`.

## Что проверять перед выдачей

- Ссылка должна возвращать сам YAML или JSON с HTTP `200`. Для Mihomo отправляйте `application/yaml`, для Xray — `application/json`. Для обоих вариантов используйте UTF-8 и ответ до 2 МиБ. Проверьте выдачу с роутера и убедитесь, что вместо профиля не приходит страница подписки, форма входа или список URI.
- Для полного Mihomo-профиля включите непустой `proxies` либо `proxy-providers` и задайте `proxy-groups` и `rules`. Используйте стабильные имена. Проверьте ссылки на группы, правила `RULE-SET`, адреса провайдеров и зависимости `dialer-proxy`. Оставляйте порты, TUN и контроллер настройкам роутера.
- Для Xray укажите осмысленный `remarks` у каждого профиля. В отдельном шаблоне маршрутизации используйте теги, уже доступные на роутере. Если правила ссылаются на геоданные, перечислите необходимые DAT-файлы и наборы в описании подписки.
- При наличии данных о трафике можно передавать `Subscription-Userinfo` с `upload`, `download` и `total` в байтах и `expire` как Unix-время в секундах. Для обновляемого профиля Mihomo поддерживаются `ETag` и `Last-Modified`. Частоту обновления задаёт пользователь в мастере.

Пример проверки HTTP-ответа Mihomo на тестовой подписке.

```sh
curl --fail --silent --show-error --location \
  --header 'Accept: text/yaml, */*' \
  --user-agent 'mihomo' \
  --output router.yaml \
  'https://sub.example.net/sub/DEMO_ID/mihomo'
```

Проверьте в тестовом роутере, что мастер показал **«Полный YAML Mihomo»**, профиль прошёл проверку ядром и после активации трафик идёт по ожидаемым правилам. Для Xray проверьте, что **«Показать правила Xray»** отображает нужную маршрутизацию и что её принимает редактор с локальной конфигурацией. Для этих проверок можно использовать обезличенные [примеры Mihomo и Xray](../tests/fixtures/subscription-baseline/README.md).
