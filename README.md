# Lunora

Lunora ist ein kleines Django-basiertes Workspace-Dashboard mit ruhiger Glas-UI. Die App bündelt Dashboard, Wetter, Kalender, Erinnerungen, Profil-/Design-Einstellungen und direkte Nachrichten zwischen Accounts.

## Funktionen

- Authentifizierung mit Registrierung, Login und Logout
- Profil- und Erscheinungsbild-Einstellungen mit Theme, Akzentfarbe, Dichte, Datumsformat, Zeitformat und Zeitzone
- Anpassbares Dashboard mit Uhr, Wetterausblick, Schnellzugriffen, kommenden Terminen, Gewohnheiten, Lesezeichen, Nachrichten-Badge und kontogespeicherter Widget-Reihenfolge
- Werkzeuge: Gewohnheiten-Tracker mit Serien, Einkaufszettel, Fokus-Timer, UML-Klassendiagramme, Whiteboards und Vokabeltrainer
- Datenexport als ZIP und Import von Markdown-Notizen sowie .ics-Kalenderdateien
- Wetterseite mit Ortssuche, Demo-Daten ohne API-Key, OpenWeather-Anbindung und Regenradar-Proxy
- Eigenständiger Kalender mit Kategorien (Termin, Meeting, Deadline, Privat, Sonstiges), fälligen Aufgaben in der Monatsübersicht, Tagesliste, kommenden Terminen und Erinnerungen; per privatem Abo-Link (iCal) in Google Kalender, Apple Kalender oder Outlook abonnierbar; umgekehrt lassen sich private Google-, Outlook- oder iCloud-Kalender per geheimer iCal-Adresse schreibgeschützt in Lunora einblenden
- Nachrichtenseite mit Direktunterhaltungen, ungelesenen Nachrichten, Live-Updates, Reaktionen, angepinnten Nachrichten, Lesestatus, Stummschalten und Blockieren
- Zentrale Benachrichtigungs-Inbox mit ungelesenem Badge, Filter und Lesestatus sowie detaillierten Kanalregeln pro Kategorie für Inbox, E-Mail und Web Push
- Web-Push-Zustellung für Termineinladungen, Erinnerungen, Aufgaben, Notizaktivitäten, Freigaben und Wetterwarnungen mit Ruhezeit, Geräte-Test und automatischer Wiederholung
- Notizbereich mit Rich-Text-Editor, Autosave, frei belegbaren Hotkeys, Hashtags, Freigaben, Versionen, privaten Anhängen, layoutgetreuem PDF-Export, Word-Import und -Export, Archiv und Papierkorb
- Doku-Bereich mit Seitenbaum, Vorlagen und Leseansicht; Seiten lassen sich mit Tickets und Releases verknüpfen
- Responsive UI mit gemeinsamen Design-Tokens, Darkmode-Kontrast, Fokuszuständen und gestylten Scrollbars

## Tech Stack

- Python 3.12+ (Django 6.1.2 erfordert mindestens 3.12; CI läuft auf 3.14)
- Django 6.1.2
- SQLite für lokale Entwicklung
- Django Templates
- Vanilla CSS und JavaScript
- Tiptap 3 und Vite für das lokal gebündelte Notiz-Frontend
- ReportLab und Pillow für den serverseitigen, berechtigungsgeprüften Notiz-PDF-Export
- pywebpush für verschlüsselte Web-Push-Zustellung mit VAPID
- cryptography für die Signaturprüfung von Passkeys (WebAuthn) bei der Zwei-Faktor-Anmeldung und der Anmeldung ohne Passwort

## Projektstruktur

```text
Lunora/
|-- app/
|   |-- migrations/              # Datenbankmigrationen
|   |-- services/                # Wetter-, Kalender- und Preference-Logik
|   |-- static/
|   |   |-- css/                 # Globale und seitenspezifische Styles
|   |   |-- js/                  # Seitenspezifische Interaktionen
|   |   `-- img/                 # Bildassets
|   |-- templates/app/           # Seiten-Templates
|   |   `-- partials/            # Wiederverwendbare Teil-Templates
|   |-- views/                   # Modulare View-Dateien
|   |-- forms.py
|   |-- models.py
|   |-- urls.py
|   `-- view_models.py
|-- lunora/                      # Django-Projektkonfiguration
|-- manage.py
|-- requirements.txt
`-- README.md
```

## Lokales Setup

Voraussetzung: Python 3.12 oder neuer (Django 6.1.2 startet mit älteren Versionen nicht). Prüfe das vor dem Anlegen des virtuellen Umfelds mit `python --version`.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -c constraints.txt
npm ci
npm run build
python manage.py migrate
python manage.py runserver
```

Der Entwicklungsserver läuft anschließend standardmäßig unter:

```text
http://127.0.0.1:8000/
```

`runserver` läuft dauerhaft, bis er mit `Ctrl+C` beendet wird.

Fällige Erinnerungs-E-Mails, Web-Push-Hinweise und Wochenberichte laufen in einem zweiten Prozess:

```powershell
python manage.py run_automations --loop
```

Dieser Prozess muss im Deployment dauerhaft, beispielsweise als eigener systemd-Service,
laufen. Benachrichtigungsereignisse werden anhand der kontoweiten Schalter und der
Kanalregeln für Kalender, Aufgaben, Notizen und Wetter verteilt. Web-Push-Hinweise
werden bei erteilter Browserfreigabe über den Service Worker zugestellt, auch wenn kein
Lunora-Tab geöffnet ist; während der persönlichen Ruhezeit bleiben sie bis zum nächsten
Automationslauf nach deren Ende vorgemerkt. Ohne eingerichtete VAPID-Schlüssel bleibt die
bisherige Zustellung bei geöffnetem Tab als Fallback verfügbar.

Für einen einzelnen Durchlauf, beispielsweise über die Windows-Aufgabenplanung oder Cron, genügt:

```powershell
python manage.py run_automations
```

## Konfiguration

Lokale Konfiguration wird aus einer `.env` im Projektroot geladen.

Beispiel:

```env
DJANGO_SECRET_KEY=dev-secret-key
DJANGO_DEBUG=true
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
DJANGO_CSRF_TRUSTED_ORIGINS=
DJANGO_LANGUAGE_CODE=de-de
DJANGO_TIME_ZONE=Europe/Berlin
DJANGO_STATIC_ROOT=staticfiles
PROFILE_IMAGE_MAX_BYTES=2097152
PROFILE_IMAGE_MAX_WIDTH=4096
PROFILE_IMAGE_MAX_HEIGHT=4096
DJANGO_PRIVATE_MEDIA_ROOT=private_media
DJANGO_DATABASE_ENGINE=sqlite
DJANGO_SQLITE_PATH=db.sqlite3

DJANGO_SECURE_SSL_REDIRECT=false
DJANGO_SESSION_COOKIE_SECURE=false
DJANGO_CSRF_COOKIE_SECURE=false
DJANGO_SECURE_HSTS_SECONDS=0

OPENWEATHER_API_KEY=
WEATHER_DEFAULT_CITY=Buende,de
WEATHER_CACHE_SECONDS=600

WEB_PUSH_VAPID_PUBLIC_KEY=
WEB_PUSH_VAPID_PRIVATE_KEY=
WEB_PUSH_VAPID_SUBJECT=
```

Wichtige Variablen:

- `DJANGO_SECRET_KEY`: Django Secret Key
- `DJANGO_DEBUG`: `true` oder `false`
- `DJANGO_ALLOWED_HOSTS`: kommagetrennte Hostliste
- `DJANGO_CSRF_TRUSTED_ORIGINS`: kommagetrennte HTTPS-Urspruenge fuer CSRF, z. B. `https://lunora.example.com`
- `DJANGO_STATIC_ROOT`: Zielordner fuer `collectstatic`, standardmaessig `staticfiles`
- `DJANGO_DATABASE_ENGINE`: lokal `sqlite`; auf dem Server bei `DJANGO_DEBUG=false` zwingend `postgresql`
- `DJANGO_SQLITE_PATH`: Pfad zur lokalen SQLite-Datei, standardmäßig `db.sqlite3`
- `DJANGO_DB_NAME`, `DJANGO_DB_USER`, `DJANGO_DB_PASSWORD`, `DJANGO_DB_HOST` und `DJANGO_DB_PORT`: PostgreSQL-Zugangsdaten
- `DJANGO_DB_CONN_MAX_AGE` und `DJANGO_DB_CONNECT_TIMEOUT`: Lebensdauer persistenter Verbindungen und Verbindungs-Timeout in Sekunden
- `DJANGO_DB_SSLMODE`: optionaler PostgreSQL-SSL-Modus; bei entfernten Datenbankdiensten üblicherweise `require` oder `verify-full`
- `DJANGO_CACHE_URL`: gemeinsamer Redis-Cache; in Produktion erforderlich, damit Login-Limits workerübergreifend gelten
- `PROFILE_IMAGE_MAX_BYTES`, `PROFILE_IMAGE_MAX_WIDTH`, `PROFILE_IMAGE_MAX_HEIGHT`: Upload-Limits fuer Profilbilder
- `DJANGO_PRIVATE_MEDIA_ROOT`: nicht öffentlich ausgelieferter Speicherort für private Notizanhänge
- `DJANGO_SECURE_SSL_REDIRECT`: HTTPS-Weiterleitung, standardmaessig aktiv wenn `DJANGO_DEBUG=false`
- `DJANGO_SESSION_COOKIE_SECURE` und `DJANGO_CSRF_COOKIE_SECURE`: Secure-Cookies, standardmaessig aktiv wenn `DJANGO_DEBUG=false`
- `DJANGO_SECURE_HSTS_SECONDS`: HSTS-Dauer in Sekunden, standardmaessig `31536000` wenn `DJANGO_DEBUG=false`
- `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` und `DJANGO_SECURE_HSTS_PRELOAD`: nur aktivieren, wenn alle Subdomains dauerhaft HTTPS-only sind
- `DJANGO_USE_X_FORWARDED_PROTO`: fuer Deployments hinter einem vertrauenswuerdigen HTTPS-Reverse-Proxy
- `LUNORA_EBAY_CLIENT_ID`, `LUNORA_EBAY_CLIENT_SECRET`: eBay-Artikel auf Wunschlisten. eBay blockiert das Abrufen der Artikelseiten, deshalb liest Lunora Titel, Preis und Bild über die offizielle Browse API. Dafür auf developer.ebay.com ein kostenloses Konto anlegen, unter „Application Keys“ ein **Production**-Keyset erzeugen und dessen App ID (Client ID) und Cert ID (Client Secret) hier eintragen. Ohne die beiden bleiben eBay-Artikel mit Platzhaltertitel stehen
- `OPENWEATHER_API_KEY` oder `WEATHER_API_KEY`: aktiviert echte Wetterdaten und Radar-Layer
- `WEATHER_CACHE_SECONDS`: Cache-Dauer fuer OpenWeather-JSON-Antworten
- `WEATHER_DEFAULT_CITY`: Standardort für Wetterdaten
- `DJANGO_LANGUAGE_CODE`: Sprache, standardmäßig `de-de`
- `DJANGO_TIME_ZONE`: Standardzeitzone, standardmäßig `Europe/Berlin`
- `DJANGO_EMAIL_BACKEND` und die `DJANGO_EMAIL_*`-Variablen: E-Mail-Zustellung für Erinnerungen und Wochenberichte
- `DJANGO_SILENCED_SYSTEM_CHECKS`: kommagetrennte Django-Check-IDs, die stummgeschaltet werden, z. B. `mail.E001`, solange ein Server ohne SMTP (Console-Backend) läuft und `check --deploy` sonst abbricht
- `DJANGO_ADMINS`: kommagetrennte `Name:email`-Liste, die bei unbehandelten Serverfehlern benachrichtigt wird, sobald `DJANGO_DEBUG=false` ist; leer und wirkungslos im lokalen Betrieb
- `DJANGO_SERVER_EMAIL`: Absenderadresse für diese Fehlerbenachrichtigungen
- `CLOUDFLARE_TURNSTILE_REQUIRED` und die `CLOUDFLARE_TURNSTILE_*`-Variablen: serverseitig validierter Bot-Schutz für die öffentliche Registrierung
- `LUNORA_AUTOMATION_INTERVAL_SECONDS`: Intervall des dauerhaft laufenden Automatikprozesses
- `LUNORA_HEALTH_REQUIRE_AUTOMATIONS`: ob `/healthz/` mit `503` antwortet, wenn der Automatikprozess seit drei Intervallen (mindestens fünf Minuten) keinen Durchlauf abgeschlossen hat; standardmäßig an, sobald `DJANGO_DEBUG=false` ist
- `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`: zentraler Login über Keycloak („Mit yfserver-Konto anmelden“), aktiv sobald alle drei gesetzt sind, z. B. `OIDC_ISSUER=https://auth.yfserver.de/realms/yfserver`; Redirect-URI im Keycloak-Client: `<Seite>/login/sso/callback/`. `OIDC_REQUIRED_GROUP` beschränkt die Anmeldung auf eine Keycloak-Gruppe (Dev-Instanz: `dev-access`). `OIDC_ONLY=true` lässt nur noch den zentralen Login zu: Passwort und Passkey bleiben Admins als Notfall-Login, Registrierung und Passwort-Reset leiten zum Login. Back-Channel Logout: Keycloak meldet eine zentrale Abmeldung per `POST /oidc/backchannel-logout/` (signiertes `logout_token`), Lunora beendet dann die passenden Sitzungen; dafür im Keycloak-Client „Backchannel logout URL“ = `https://<Seite>/oidc/backchannel-logout/` setzen und „Backchannel logout session required“ einschalten
- `LUNORA_MCP_CLIENT_IDS`: Keycloak-Clients (kommagetrennt, z. B. `lunora-mcp`), mit deren Tokens KI-Assistenten wie Claude oder Gemini über MCP auf den Einkaufszettel zugreifen dürfen; leer: kein MCP-Endpunkt. Dazu den Schalter „KI-Assistenten …“ unter `/administration/` einschalten (Standard: aus). Einrichtung siehe „KI-Assistenten (MCP)“ unten
- `CLOUDFLARE_AI_ACCOUNT_ID`, `CLOUDFLARE_AI_API_TOKEN`: Cloudflare Workers AI (Token aus der Vorlage „Workers AI“) für die KI-Zusammenfassung von Tickets und den KI-Chat; leer geht beides nur mit einem eigenen API-Key des Nutzers. `CLOUDFLARE_AI_MODEL` und `CLOUDFLARE_AI_TIMEOUT` gelten für die Zusammenfassung (das Zeitlimit auch für den Chat)
- `CLOUDFLARE_AI_CHAT_MODEL`: Modell des KI-Chats, muss Werkzeugaufrufe können (Standard `@cf/zai-org/glm-4.7-flash`). `CLOUDFLARE_AI_VISION_MODEL`: Modell für Nachrichten mit Bildern (Standard `@cf/google/gemma-4-26b-a4b-it`). `CLOUDFLARE_AI_CHAT_DAILY_NEURONS`: Tagesgrenze des Chats samt Spracheingabe in Neurons (Standard 4500), gezählt nach den Preisen der Standardmodelle. Kostenlos sind 10.000 am Tag je Cloudflare-Konto, für Produktion, Dev-Instanz und Zusammenfassungen zusammen
- `LUNORA_CLIENT_IP_HEADER`: Header mit der echten Client-IP für das Audit-Log in der Administration, z. B. `CF-Connecting-IP` hinter Cloudflare; leer (Standard) nimmt `REMOTE_ADDR`. Nur setzen, wenn alle Anfragen über diesen Proxy kommen, sonst lässt sich die IP fälschen
- `LUNORA_TITLE_SUFFIX`: Zusatz am Ende jedes Seitentitels, z. B. `-dev` auf der Dev-Instanz („Anmelden • Lunora-dev“); leer (Standard) in der Produktion
- `LUNORA_WEEKLY_SUMMARY_HOUR`: lokale Montagstunde, ab der ein Wochenbericht versendet wird
- `WEB_PUSH_VAPID_PUBLIC_KEY`: öffentlicher URL-safe-Base64-Schlüssel für Browser-Abonnements
- `WEB_PUSH_VAPID_PRIVATE_KEY`: geheimer VAPID-Schlüssel oder Pfad zu einer PEM-Datei außerhalb des Repositorys
- `WEB_PUSH_VAPID_SUBJECT`: Kontaktkennung des Betreibers, beispielsweise `mailto:webmaster@example.com`
- `WEB_PUSH_ALLOWED_ENDPOINT_HOSTS`: erlaubte Push-Dienst-Domains; schützt den späteren Versand vor frei wählbaren Ziel-URLs
- `WEB_PUSH_TTL_SECONDS`, `WEB_PUSH_TIMEOUT_SECONDS` und `WEB_PUSH_MAX_ATTEMPTS`: Zustellungsdauer, Netzwerk-Timeout und Wiederholungsgrenze

Ohne Wetter-API-Key zeigt Lunora Demo-Wetterdaten und eine Radar-Vorschau.

### VAPID-Schlüssel für Web Push

Ein Schlüsselpaar wird einmal pro Installation erzeugt und anschließend dauerhaft
außerhalb des Repositorys aufbewahrt. Nach Installation der Python-Abhängigkeiten:

```text
vapid --gen
vapid --applicationServerKey --private-key private_key.pem
```

Der zweite Befehl liefert den öffentlichen `WEB_PUSH_VAPID_PUBLIC_KEY`. Für
`WEB_PUSH_VAPID_PRIVATE_KEY` kann direkt der geschützte Pfad zu `private_key.pem`
verwendet werden. Der private Schlüssel darf weder committet noch in Logs ausgegeben
werden. Nach einer Änderung der drei VAPID-Variablen müssen Web- und Automationsdienst
neu gestartet werden.

### Datenbank lokal und auf dem Ubuntu-Server

Lokal bleibt SQLite der Standard. Solange `DJANGO_DEBUG=true` ist, genügt:

```env
DJANGO_DATABASE_ENGINE=sqlite
DJANGO_SQLITE_PATH=db.sqlite3
```

Auf dem Ubuntu-Server wird PostgreSQL verwendet. Die produktive `.env` enthält beispielsweise:

```env
DJANGO_DEBUG=false
DJANGO_DATABASE_ENGINE=postgresql
DJANGO_DB_NAME=lunora
DJANGO_DB_USER=lunora
DJANGO_DB_PASSWORD=ein-langes-zufaelliges-passwort
DJANGO_DB_HOST=127.0.0.1
DJANGO_DB_PORT=5432
DJANGO_DB_CONN_MAX_AGE=60
DJANGO_DB_CONNECT_TIMEOUT=10
```

Bei einer PostgreSQL-Datenbank auf einem anderen Server sollte zusätzlich ein geeigneter
`DJANGO_DB_SSLMODE` wie `require` oder `verify-full` gesetzt werden. SQLite wird bei
`DJANGO_DEBUG=false` absichtlich abgelehnt, damit eine Produktionsinstallation nicht
versehentlich mit der lokalen Datei startet. Nach dem Anlegen der Datenbank werden die
Migrationen auf dem Ubuntu-Server mit `python manage.py migrate` angewendet.

Die vollständige Ubuntu-, Gunicorn-, Nginx- und Cloudflare-Reihenfolge steht in
[`DEPLOYMENT.md`](DEPLOYMENT.md).

## KI-Assistenten (MCP)

Lunora bietet unter `https://<Seite>/mcp` einen MCP-Server (Model Context Protocol, Streamable HTTP) an, über den KI-Assistenten wie Claude oder Gemini den Einkaufszettel anzeigen, Artikel daraufsetzen und abhaken Wunschlisten lesen, anlegen und per Produktlink füllen Aufgaben anzeigen, anlegen, bearbeiten, abhaken, verschieben und löschen , Termine anzeigen, eintragen, verschieben und löschen, Urlaube und Feiertage aus dem Urlaubsplaner sehen sowie Notizen suchen, lesen, anlegen und ergänzen und das Wetter abfragen. Was sie davon dürfen, legt jeder unter Einstellungen → Sicherheit → „KI-Assistenten“ fest; neue Bereiche sind dort zunächst gesperrt. Angemeldet wird über Keycloak per OAuth; Lunora nimmt nur Access-Tokens der in `LUNORA_MCP_CLIENT_IDS` genannten Clients an und ordnet sie über die Keycloak-ID dem Lunora-Konto zu. Ein Konto muss dafür einmal über „Mit yfserver-Konto anmelden“ verknüpft worden sein; neue Konten legt der MCP-Zugang nicht an.

Einrichtung:

1. In Keycloak (Realm von `OIDC_ISSUER`) einen eigenen Client anlegen, z. B. `lunora-mcp`: OpenID Connect, „Client authentication“ an (vertraulich), nur „Standard flow“, PKCE-Methode `S256`. Als „Valid redirect URIs“ die Callback-Adresse des Assistenten eintragen, für Claude `https://claude.ai/api/mcp/auth_callback`, für andere die, die sie beim Einrichten nennen. Mit `OIDC_REQUIRED_GROUP` (Dev-Instanz) muss ein Gruppen-Mapper `groups` auch ins Access-Token schreiben.
2. `LUNORA_MCP_CLIENT_IDS=lunora-mcp` in die `.env`, Dienst neu starten.
3. Unter `/administration/` den Schalter „KI-Assistenten (Claude, Gemini) …“ einschalten.
4. Jeder Nutzer legt unter Einstellungen → Sicherheit → „KI-Assistenten“ pro Bereich fest, was Assistenten dürfen (kein Zugriff, nur lesen, lesen und ändern); dort steht auch die Connector-Adresse. Der Einkaufszettel ist anfangs auf „lesen und ändern“, später hinzukommende Bereiche auf „kein Zugriff“.
5. Im Assistenten einen eigenen Connector anlegen: URL `https://<Seite>/mcp`, unter den erweiterten Einstellungen Client-ID und Client-Secret aus Keycloak. Beim Verbinden öffnet sich die Keycloak-Anmeldung.

Die Anfragen kommen von den Servern des Assistenten, nicht aus einem Browser, und zwar an Lunora und beim Anmelden auch an Keycloak. Cloudflare darf sie deshalb nicht blockieren: je eine WAF-Regel mit Aktion „Skip“ (Managed Rules, Browser Integrity Check, Security Level, Super Bot Fight Mode) für `lunora.yfserver.de` mit Pfad ab `/mcp` oder `/.well-known/oauth-protected-resource` und für `auth.yfserver.de` mit Pfad ab `/.well-known/`, `/realms/yfserver/.well-known/` oder `/realms/yfserver/protocol/openid-connect/token`. Den kostenlosen Bot Fight Mode umgeht eine Skip-Regel nicht; ist er an, scheitert die Verbindung. Assistenten rufen die Adresse ohne abschließenden Schrägstrich auf, eine Regel auf `/mcp/` greift deshalb nicht. Die Dev-Instanz bekommt den Zugang nicht: Cloudflare Access davor lässt die Server der Assistenten nicht durch, also `LUNORA_MCP_CLIENT_IDS` dort leer lassen.

## Tests und Checks

```powershell
python manage.py check
python manage.py test
npm test
npm run build
```

Linting und Formatierung (Konfiguration in `pyproject.toml`, `eslint.config.js`, `.prettierrc.json`; wird in der CI erzwungen):

```powershell
pip install -r requirements-dev.txt -c constraints.txt
ruff check .
ruff format .
npm run lint
npm run format
```

Der Notizeditor wird aus `frontend/` nach `app/static/js/bundles/notes.js` gebaut. Die npm-Versionen sind in `package-lock.json` festgeschrieben.

Für Python legen `requirements.txt` und `requirements-dev.txt` nur die direkten Abhängigkeiten fest. `constraints.txt` hält zusätzlich jede indirekte Abhängigkeit auf der getesteten Version fest; CI und `scripts/deploy.sh` installieren immer mit `-c constraints.txt`, damit Produktion genau den getesteten Stand bekommt. Nach jeder Änderung an einer `requirements*.txt` die Datei neu erzeugen (in Git Bash oder auf Linux, weil `>` in Windows PowerShell 5.1 kein reines UTF-8 schreibt):

```bash
python -m pip install -r requirements-dev.txt
python -m pip freeze > constraints.txt
```

Weicht ein Pin in `requirements*.txt` von `constraints.txt` ab, bricht `pip install` mit einem Konflikt ab – das ist die Erinnerung, die Datei neu zu erzeugen.

Notizen und Doku-Seiten im Papierkorb werden nach 30 Tagen durch folgenden Command endgültig gelöscht. In einer Deployment-Umgebung sollte er täglich eingeplant werden:

```powershell
python manage.py purge_expired_notes
```

## Entwicklungshinweise

- Views sind nach Bereichen in `app/views/` aufgeteilt.
- Daten für Templates sollten bevorzugt in `app/view_models.py` vorbereitet werden.
- Externe oder wiederverwendbare Logik gehört nach `app/services/`.
- Seitenspezifische Styles und Skripte liegen in `app/static/css/` und `app/static/js/`.
- Bei Änderungen an Models immer Migrationen erstellen und mit Tests absichern.

## Sicherheit

- Keine echten Secrets, API-Keys, privaten Kalenderlinks, lokalen Datenbanken oder Uploads committen.
- `.env`, `db.sqlite3` und `media/` sind lokale Entwicklungsdaten.
- Kalender-Abo-Links (`/calendar/feed/<token>.ics`) sind ohne Login abrufbar; das Token ist das einzige Geheimnis. Es wird nur in den eigenen Einstellungen angezeigt und lässt sich dort neu erzeugen oder deaktivieren. Google Kalender aktualisiert abonnierte Kalender nur etwa alle 8–24 Stunden.
- Geheime iCal-Adressen externer Kalender werden wie Passwörter behandelt: Lunora zeigt sie nach dem Speichern nicht wieder an, exportiert und loggt sie nicht und ruft sie nur über öffentliche Adressen ab (kein Zugriff auf interne Netze, auch nicht über Weiterleitungen oder DNS). Den Abruf übernimmt der `run_automations`-Prozess etwa alle 30 Minuten.
- Notizanhänge liegen unter `DJANGO_PRIVATE_MEDIA_ROOT` und dürfen nur über die berechtigungsgeprüften Download-Endpunkte ausgeliefert werden.
- Wetter-API-Keys bleiben serverseitig und werden nicht an Browser-JavaScript weitergegeben.
