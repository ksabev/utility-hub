# Utility Hub

**[English below](#english)**

Utility Hub влиза в клиентските портали на Електрохолд, Овергаз и Софийска вода, сваля фактурите и ги
показва като графики, цени и таблици. Тук работи като app на Home Assistant:

- **Отваря се от страничното меню.** Зад login-а на Home Assistant е, без отделна парола и без отворен порт.
- **Integration-ът се открива сам.** След първия старт в *Settings → Devices & services* се появява
  „Utility Hub — Discovered“. Натискаш *Add*: адресът и API token-ът вече са попълнени. Integration-ът
  се инсталира отделно, през HACS: [ha-utility-hub](https://github.com/ksabev/ha-utility-hub).
- **Данните са в backup-ите на Home Assistant:** базата, ключът за шифроване и PDF фактурите.

## Първи стъпки

1. Стартирай app-а и го отвори от страничното меню (или с *Open Web UI*).
2. **Настройки → Доставчици**: добави акаунтите си. Паролите се пазят шифровани (AES-256-GCM).
3. **Обнови сега** — първото теглене отнема минута-две (сваля историята на фактурите).

## Директен достъп

Портът 8080 е изключен по подразбиране. Ако го включиш (*Configuration → Network*), уеб интерфейсът
става достъпен без login-а на Home Assistant. Пусни го само в доверена мрежа.

---

<a id="english"></a>

## English

Utility Hub logs in to the customer portals of Electrohold, Overgas and Sofiyska voda, downloads the
invoices and shows them as charts, prices and tables. As a Home Assistant app:

- **It opens from the sidebar**, behind Home Assistant's login: no separate password, no open port.
- **The integration is discovered automatically.** After the first start, *Settings → Devices &
  services* shows "Utility Hub — Discovered"; press *Add* and the address and API token are already
  filled in. Install the integration itself with HACS: [ha-utility-hub](https://github.com/ksabev/ha-utility-hub).
- **Its data is in Home Assistant's backups**: the database, the encryption key and the invoice PDFs.

### Getting started

1. Start the app and open it from the sidebar (or with *Open Web UI*).
2. **Настройки → Доставчици** (Settings → Providers): add your accounts. Passwords are stored encrypted
   (AES-256-GCM).
3. **Обнови сега** (Refresh now): the first run takes a minute or two (it downloads the invoice history).

The UI is in Bulgarian.

### Direct access

Port 8080 is off by default. Turning it on (*Configuration → Network*) makes the web UI reachable without
Home Assistant's login; only do that on a trusted network.
