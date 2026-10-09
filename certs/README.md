# Доверенные сертификаты

Здесь лежат корневой и промежуточный сертификаты **НУЦ Минцифры России** —
ими подписан сертификат MAX Bot API (`platform-api2.max.ru`). Без них Python
падает с ошибкой:

```
SSLCertVerificationError: unable to get local issuer certificate
```

| Файл | Subject CN | SHA-256 отпечаток |
|---|---|---|
| `russian_trusted_root_ca.pem` | Russian Trusted Root CA | `D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31` |
| `russian_trusted_sub_ca.pem` | Russian Trusted Sub CA | `BBBDE2103E790B999EC62BD03CF625A5A2E7C316E10AFE6A490EEDEAD8B3FD9B` |

Источник — официальная раздача НУЦ Минцифры:

- <https://gu-st.ru/content/Other/doc/russian_trusted_root_ca.cer>
- <https://gu-st.ru/content/Other/doc/russian_trusted_sub_ca.cer>

Файлы отдаются в формате PEM, несмотря на расширение `.cer`.

Проверить отпечаток у себя:

```bash
openssl x509 -in certs/russian_trusted_root_ca.pem -noout -fingerprint -sha256
```

Проверено вручную: одного корневого сертификата достаточно, чтобы TLS-соединение
с `platform-api2.max.ru` проходило (TLSv1.3). Промежуточный добавлен для полноты —
так рекомендует НУЦ.

## Если в контейнере уже есть сертификаты Минцифры

Задайте переменную `EXTRA_CA_BUNDLE` — путь к файлу или каталогу с сертификатами.
Тогда содержимое `certs/` не используется, а берутся указанные файлы (они
добавляются к системным доверенным центрам, а не заменяют их).
