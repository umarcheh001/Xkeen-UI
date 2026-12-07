# Synthetic subscription baseline

Все данные написаны для тестов Xkeen UI; UUID и адреса вымышленные. Используются
зарезервированные домены `example.com`; сетевых запросов к ним в тестах нет.
Базовая матрица и SHA-256: `manifest.json`; результаты: `docs/subscription-stage0/`.

`age-envelope.txt` — намеренно неполный envelope без ciphertext/ключа. Он нужен
для фиксации текущего отказа и будущего распознавания, не для проверки AGE decrypt.
`uri-base64.txt` — обычный base64 файла `uri.txt`. В JSON нет учётных данных
реальной подписки. `chain-provider.yaml` сохраняет provider override и вложенную
группу, что потерялось бы при простом извлечении `proxies`.
