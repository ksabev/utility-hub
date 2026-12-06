<p align="center"><img src="app/static/icon.svg" width="96" alt=""></p>

# Utility Hub

**[ENGLISH VERSION BELOW](#english)**

Self-hosted табло за битовите сметки в България: ток, газ и вода. Влиза в клиентските портали на
доставчиците, сваля фактурите заедно с PDF-ите, чете консумацията и разбивката на цената и пази всичко в
локална SQLite база. Получаваш графики и анализи, CSV експорти, API за Grafana и интеграция с Home
Assistant.

Данните остават при теб: няма облак, няма акаунт при трети страни.

![Табло](docs/screenshots/dashboard.png)

## Доставчици

| Доставчик | Услуга | Какво се взима |
|---|---|---|
| Електрохолд | ток | фактури, показания по измервател, дневни/нощни kWh, разбивка на цената от PDF |
| Овергаз | природен газ | фактури, m³ / MWh, разбивка от PDF (газ, разпределение, снабдяване, ДДС) |
| Софийска вода | вода | фактури, m³, тарифа по услуги, вид отчет (изчислен / реален), период за самоотчет |

Всеки доставчик е отделен модул в `app/providers/`, който имплементира `Provider`
(`app/providers/base.py`). Полетата, които декларира, се показват автоматично в UI-а. Добавянето на
нов доставчик не изисква промени другаде.

## Какво умее

- **Табло:** основните числа, месечните сметки в €, kWh по измервател, газ в MWh, вода в m³
- **Отделен таб за ток, газ и вода:** текущи цени с ДДС, накъде отиват парите, история на тарифите,
  таблица по фактури; архив с оригиналните PDF-и
- **Самоотчет:** известие, когато се отвори периодът при доставчика, и напомняне ден преди да се затвори,
  ако още няма подадено показание. С бутони „Подай“ (отваря портала) и „Подадох“
- **Известия през [ntfy](https://ntfy.sh):** при грешка или след всяко обновяване
- **График:** седмично обновяване, наваксва при старт, бутон „Обнови сега“
- **Home Assistant:** [ha-utility-hub](https://github.com/ksabev/ha-utility-hub) дава цените за
  Energy dashboard-а (дневна/нощна/текуща тарифа, в €/kWh и €/MWh), сметките по измервател и сензор за
  самоотчета
- **Експорти:** CSV (UTF-8 BOM, отваря се направо в Excel) и консистентно копие на SQLite базата
- **API:** JSON с Bearer token: `/api/ha`, `/api/{table}` (за Grafana Infinity), `/api/status`,
  `/health`, OpenAPI на `/docs`
- **InfluxDB 2.x:** по избор
- **Шифровани тайни:** паролите за порталите и API token-ът се пазят шифровани (AES-256-GCM, виж
  [Сигурност](#сигурност))

| | |
|---|---|
| ![Ток](docs/screenshots/electricity.png) | ![Вода](docs/screenshots/water.png) |

## Пускане

```sh
docker run -d --name utility-hub -p 8090:8080 -v ./data:/data ghcr.io/ksabev/utility-hub:latest
# или от source: docker compose up -d --build     → http://localhost:8090
```

Image-ът е за amd64 и arm64 (Raspberry Pi 4/5). След това добави акаунтите си в **Настройки → Доставчици**.

Искаш първо да разгледаш с примерни данни?

```sh
DATA_DIR=./demo python -m scripts.demo_data
DATA_DIR=./demo uvicorn app.main:app --port 8090
```

### Като app в Home Assistant

*Settings → Apps → App store → ⋮ → Repositories* → добави `https://github.com/ksabev/utility-hub` и
инсталирай **Utility Hub**. Отваря се от страничното меню, зад login-а на Home Assistant. Integration-ът
([ha-utility-hub](https://github.com/ksabev/ha-utility-hub), през HACS) се открива сам, с готов адрес и
API token. Данните влизат в backup-ите на Home Assistant.

**Местене** (например от Docker в app-а на Home Assistant): *Настройки → Експорти → Свали пълен архив* на
старата инсталация, *Възстанови* на новата. Архивът носи базата, ключа и PDF-ите, така че паролите остават.

Всичко се пази в `./data`:

| Файл | Какво е |
|---|---|
| `utility-hub.db` | SQLite базата |
| `secret.key` | главният ключ за шифроване. Направи му backup. Ако го загубиш, въвеждаш паролите наново, но данните остават |
| `sources/<id>/` | свалените PDF фактури |

### Настройки (env)

| Променлива | По подразбиране | |
|---|---|---|
| `AUTH_USER`, `AUTH_PASSWORD` | няма | HTTP basic auth за UI + API. **Без тях няма никаква защита**, затова дръж приложението в доверена мрежа |
| `SECRET_KEY` | генерира се в `data/secret.key` | главен ключ, 32 случайни байта в base64url |
| `CRYPTO_ALG` | `aes256gcm` | алгоритъм за шифроване: `aes256gcm` или `chacha20poly1305` |
| `TZ` | `Europe/Sofia` | часова зона за графика |
| `DATA_DIR` | `/data` | директория за данните |

## Сигурност

- Приложението е предвидено за **локална мрежа**. Ако го пускаш навън, сложи го зад reverse proxy с TLS
  и включи `AUTH_USER`/`AUTH_PASSWORD`. API-то заключи с token от Настройки → Интеграции.
- **Шифроване на тайните:** използва се AES-256-GCM. Всяка шифрована стойност носи името на алгоритъма
  си (`enc:<alg>:…`), така че алгоритъмът се сменя с `CRYPTO_ALG`, а при старт старите стойности се
  шифроват наново с новия. Всеки алгоритъм получава собствен ключ, изведен с HKDF-SHA256 от главния ключ.
- **Защо симетричен 256-битов ключ, а не „post-quantum“ алгоритъм:** ML-KEM и ML-DSA защитават обмяната
  на ключове и подписите. При шифроване на диск с локален ключ няма нито едното, нито другото. Срещу
  квантов компютър симетричният шифър губи половината от силата си (алгоритъмът на Grover), затова
  256-битов ключ остава с ~128 бита сигурност. Квантово устойчивата обмяна на ключове е работа на TLS
  слоя, тоест на reverse proxy-то.

## Разработка

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
DATA_DIR=./data .venv/bin/uvicorn app.main:app --reload --port 8090
.venv/bin/python -m pytest
```

Тестовете на парсерите ползват синтетичен, анонимизиран текст от фактури. **Не commit-вай истински
фактури или страници от порталите.**

Стек: FastAPI, Jinja2 + htmx, Chart.js, SQLite, pdfplumber. Без build стъпка. Интерфейсът е на
български.

## Лиценз

[AGPL-3.0](LICENSE)

---

<a id="english"></a>

# Utility Hub (English)

Self-hosted dashboard for household utility bills in Bulgaria: electricity, gas and water. It logs in to
the providers' customer portals, downloads invoices (PDFs included), parses consumption and the tariff
breakdown, and keeps everything in a local SQLite database. You get charts and analytics, CSV exports,
an API for Grafana and a Home Assistant integration.

Your data stays with you: no cloud, no third-party account.

## Providers

| Provider | Utility | Data |
|---|---|---|
| Electrohold | electricity | invoices, readings per meter, day/night kWh, PDF tariff breakdown |
| Overgas | natural gas | invoices, m³ / MWh, PDF price breakdown (gas, distribution, supply, VAT) |
| Sofiyska voda | water | invoices, m³, tariff per service, reading type (estimated / real), self-reading window |

Each provider is one module in `app/providers/` implementing `Provider` (`app/providers/base.py`). The
form fields it declares are rendered in the UI automatically, so a new provider needs no changes
elsewhere.

## Features

- **Dashboard:** key numbers, monthly bills in €, electricity kWh per meter, gas MWh, water m³
- **A tab per utility** (electricity, gas, water): current prices incl. VAT, where the money goes, tariff
  history and per-invoice tables; invoice archive with the original PDFs
- **Self-reading reminders:** a push when the provider's window opens and one the day before it closes
  unless a reading is already on record, with "submit" (opens the portal) and "done" buttons
- **[ntfy](https://ntfy.sh) notifications:** on failure or after every run
- **Schedule:** weekly collection, catch-up on startup, manual "refresh now"
- **Home Assistant:** [ha-utility-hub](https://github.com/ksabev/ha-utility-hub) provides prices for the
  Energy dashboard (day/night/current tariff, in €/kWh and €/MWh), bills per meter and a self-reading
  window sensor
- **Exports:** CSV (UTF-8 BOM, opens directly in Excel) and a consistent SQLite snapshot
- **API:** JSON with a Bearer token: `/api/ha`, `/api/{table}` (Grafana Infinity friendly),
  `/api/status`, `/health`, OpenAPI at `/docs`
- **InfluxDB 2.x:** optional
- **Encrypted secrets:** provider passwords and the API token are stored encrypted (AES-256-GCM, see
  [Security](#security))

The UI is in Bulgarian (the providers are Bulgarian).

![Gas](docs/screenshots/gas.png)

## Run

```sh
docker run -d --name utility-hub -p 8090:8080 -v ./data:/data ghcr.io/ksabev/utility-hub:latest
# or from source: docker compose up -d --build     → http://localhost:8090
```

The image is built for amd64 and arm64 (Raspberry Pi 4/5). Then add your provider accounts under **Настройки → Доставчици** (Settings → Providers).

To look around with made-up data first:

```sh
DATA_DIR=./demo python -m scripts.demo_data
DATA_DIR=./demo uvicorn app.main:app --port 8090
```

### As a Home Assistant app

*Settings → Apps → App store → ⋮ → Repositories* → add `https://github.com/ksabev/utility-hub` and
install **Utility Hub**. It opens from the sidebar, behind Home Assistant's login. The integration
([ha-utility-hub](https://github.com/ksabev/ha-utility-hub), via HACS) is discovered automatically, with
the address and API token filled in. Its data is part of Home Assistant's backups.

**Moving** (e.g. from Docker to the Home Assistant app): *Settings → Exports → full backup* on the old
installation, *restore* on the new one. The archive carries the database, the key and the PDFs, so stored
passwords keep working.

All state lives in `./data`:

| File | What |
|---|---|
| `utility-hub.db` | SQLite database |
| `secret.key` | master encryption key. Back it up: losing it means re-entering passwords, not losing data |
| `sources/<id>/` | downloaded invoice PDFs |

### Configuration (env)

| Variable | Default | |
|---|---|---|
| `AUTH_USER`, `AUTH_PASSWORD` | unset | HTTP basic auth for UI + API. **Unset means no auth at all**, so keep the app on a trusted network |
| `SECRET_KEY` | generated into `data/secret.key` | master key, 32 random bytes in base64url |
| `CRYPTO_ALG` | `aes256gcm` | encryption algorithm: `aes256gcm` or `chacha20poly1305` |
| `TZ` | `Europe/Sofia` | schedule timezone |
| `DATA_DIR` | `/data` | state directory |

## Security

- The app is meant for a **local network**. If you expose it, put it behind a TLS reverse proxy and set
  `AUTH_USER`/`AUTH_PASSWORD`. Lock the API with a token from Settings → Integrations.
- **Secrets at rest** use AES-256-GCM. Every stored value names its algorithm (`enc:<alg>:…`), so the
  algorithm is switched with `CRYPTO_ALG` and old values are re-encrypted on startup. Each algorithm gets
  its own key, derived with HKDF-SHA256 from the master key.
- **Why a 256-bit symmetric key and not a "post-quantum" algorithm:** ML-KEM and ML-DSA protect key
  exchange and signatures, and encryption at rest with a local key involves neither. Against a quantum
  computer a symmetric cipher loses half its strength (Grover's algorithm), so a 256-bit key keeps ~128
  bits of security. Quantum-safe key exchange belongs to the TLS layer, i.e. your reverse proxy.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
DATA_DIR=./data .venv/bin/uvicorn app.main:app --reload --port 8090
.venv/bin/python -m pytest
```

Parser tests use synthetic, anonymised invoice text. **Never commit real invoices or portal pages.**

Stack: FastAPI, Jinja2 + htmx, Chart.js, SQLite, pdfplumber. No build step.

## License

[AGPL-3.0](LICENSE)
