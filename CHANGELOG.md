# Changelog

All notable changes to Lunora are documented here, newest first. This project doesn't cut
versioned releases, so entries are grouped by date instead of a version number. Format loosely
follows [Keep a Changelog](https://keepachangelog.com/).

## Unreleased

- Behoben: In schmaleren Fenstern und auf Tablets im Querformat (etwa 1024 px) lag „Tools“ in der Kopfzeile unter der Lupe. Menü und Symbole stehen jetzt bei jeder Breite nebeneinander (LUNORA-209).
- Notizen: Eine ältere Fassung aus dem Versionsverlauf lässt sich mit „Als neue Notiz“ kopieren, die aktuelle Notiz bleibt dabei unverändert. Auf dem Handy ist der Versionsverlauf jetzt auch lesbar. Der Datenexport enthält jetzt auch die älteren Fassungen deiner Notizen (LUNORA-170).
- Android-App: Neu ist das Widget „Termine“. Es zeigt die nächsten Termine mit Tag und Uhrzeit auf dem Startbildschirm, ein Tipp öffnet den Termin (LUNORA-208). Heruntergeladene Dateien behalten in der App außerdem ihren Namen, auch mit Umlauten.
- Verträge & Abos: An jeden Vertrag lassen sich jetzt PDFs und Bilder hängen, zum Beispiel der unterschriebene Vertrag oder die Kündigungsbestätigung (Büroklammer auf der Karte, bis zu zehn Dateien). Sie öffnen sich direkt im Browser, und nur du siehst sie. Papierkorb und Datenexport nehmen sie mit (LUNORA-207).
- KI-Chat: Der Chat kann jetzt auch ändern. Er verschiebt eigene Termine (auch aus Google Kalender), ändert Titel und Ort, gibt Aufgaben eine neue Fälligkeit und trägt gemeinsame Ausgaben ein. Für eine Ausgabe reicht ein Foto vom Kassenbeleg. Bei einem geänderten Termin steht dabei, wann er vorher war (LUNORA-206).
- Tickets: Schiebt ein Merge in den Release-Branch ein Ticket auf „Erledigt“, kommt es jetzt auch gleich in das Release des Tages, zum Beispiel „2026-12-29“. Lunora legt das Release an, wenn es noch fehlt; ein schon gesetztes Release bleibt. Ein Statuswechsel durch GitHub steht außerdem nur noch einmal im Verlauf (LUNORA-205).
- KI-Chat: Fragen wie „Welche offenen Tickets habe ich im aktuellen Sprint?“ beantwortet der Chat jetzt richtig. Er kann Tickets nach Sprint, Backlog, Projekt, Status und Bearbeiter filtern und verlinkt sie auf ihre Seite; vorher zählte er alle offenen Tickets auf.
- Behoben: Sind Googles Flash-Modelle überlastet, brach der KI-Chat mit eigenem Gemini-Key nach 30 Sekunden ab. Nach spätestens 15 Sekunden oder bei einer Störung antwortet jetzt für fünf Minuten das schnellere Modell `gemini-flash-lite-latest` mit demselben Key, danach versucht Lunora es wieder mit dem gewählten. Das gilt auch für die KI-Knöpfe und Fragen in der Suche. Unter der Überschrift des Chats steht, welches Modell gerade antwortet.
- KI-Chat: Unterhaltungen bleiben jetzt gespeichert, bis man sie löscht. Links steht eine Liste aller Chats (am Handy hinter dem Uhr-Symbol), jeder lässt sich wieder öffnen, umbenennen und löschen. Lunora öffnet den letzten Chat, wenn er nicht länger als zwölf Stunden her ist.
- KI-Chat: Neu ist ein Gedächtnis. „Merk dir, …“ gilt für alle späteren Chats, und auch Dauerhaftes wie Vorlieben merkt sich der Chat selbst und zeigt es an. Unter „Gedächtnis“ lassen sich Einträge ansehen, ergänzen und löschen oder alles abschalten.
- Behoben: Wer im KI-Chat die Seite verließ, während eine Antwort unterwegs war, fand danach einen leeren Chat vor. Die Frage wird jetzt sofort gespeichert, die Antwort entsteht weiter und erscheint beim Zurückkommen. Schlägt eine Antwort fehl, bleibt die Frage stehen und lässt sich mit einem Klick wiederholen.
- KI-Chat: Unter der Überschrift steht jetzt, wie viel vom kostenlosen Tageskontingent noch übrig ist, wann es neu beginnt und wie viele eigene Nachrichten heute noch gehen. Der Balken ändert sich nach jeder Antwort. Mit eigenem API-Key, zum Beispiel von Google Gemini, stehen dort die heutigen Anfragen und Tokens. Unter „Anbieter“ lässt sich das Tageslimit eintragen, dann zeigt der Balken, wie viele Anfragen noch übrig sind. Ist das Limit von Gemini einmal erreicht, übernimmt Lunora es selbst. Gezählt wird nur, was Lunora schickt (LUNORA-204).
- Behoben: Am Handy verdeckt die Tastatur das Eingabefeld nicht mehr. Die Seite passt sich dem freien Platz an, in Chats bleiben die letzten Nachrichten über dem Feld sichtbar, und die Leiste am unteren Rand verschwindet beim Schreiben. Verdecken Tastatur oder feste Knöpfe ein Feld trotzdem, zum Beispiel die Beschreibung unter „Ticket erstellen“, rückt es von selbst in die Mitte (LUNORA-203).
- Android-App: Für die Dev-Instanz gibt es jetzt eine eigene App „Lunora-Dev“ mit „DEV“-Icon, die sich neben Lunora installiert. Sie entsteht bei jeder Änderung an der App auf `develop` und steht im YFAppstore nur nach der Anmeldung bereit (LUNORA-202).
- Handy: Die Leiste am unteren Rand passt sich dem Bereich an. Im Kalender stehen dort Kalender, Woche, Urlaub und Kontakte, bei Einkauf und Rezepten, Finanzen, Gewohnheiten und den Teamwerkzeugen jeweils die Seiten, die dazugehören. „Lunora“ ganz links öffnet wie bei den Tickets alle Bereiche; auf den übrigen Seiten bleibt die normale Leiste (LUNORA-200).
- Android-App: Die Statusleiste mit Uhrzeit und Akku ist jetzt durchsichtig, die Seite läuft dahinter weiter. Beim Scrollen wird der Inhalt dort weichgezeichnet, damit die Uhrzeit lesbar bleibt (LUNORA-201).
- Notizen am Handy: Eine geöffnete Notiz passt jetzt immer auf den Bildschirm und scrollt nicht mehr seitlich, auch mit Tabellen und Kästen aus Word. Das Blatt geht bis an den Rand, Spalten werden schmaler, und nur Tabellen mit sehr vielen Spalten lassen sich für sich verschieben. Eingabefelder wie „Name“ und „Klasse“ stehen untereinander neben ihrer Beschriftung, Überschriften sind kleiner, und oben bleibt nur der Titel mit „⋯“ für alle Aktionen und Tags, sodass der Text viel weiter oben beginnt (LUNORA-199).
- Lunora am Handy: Alle Seiten sind jetzt wie eine App aufgebaut. Start, Kalender, Tickets, Notizen und „Mehr“ liegen als feste Leiste am unteren Rand, „Mehr“ öffnet alle übrigen Bereiche. Neues legt ein schwebender Knopf an, das Formular fährt von unten herein und bleibt bei einem Fehler offen; das gilt für alle Werkzeuge mit Formular, für neue Unterhaltungen und den Urlaubsplaner. Ein offener Chat, eine Notiz und eine Doku-Seite im Editor füllen den ganzen Bildschirm, Chat-Details öffnen sich über das Info-Symbol. Werkzeuge, Rezepte und Listen stehen als kompakte Zeilen untereinander, und auf kleinen Handys (320 px) ragt nichts mehr über den Rand. Am Tablet und Computer ändert sich nichts.
- Tickets am Handy: Das Board zeigt immer nur eine Spalte und ist nur so lang wie diese, gewechselt wird per Wischen oder über Reiter, die beim Scrollen oben stehen bleiben. Der Reiter „Backlog“ öffnet das Backlog direkt, ohne an „Erledigt“ vorbeizuscrollen. „Erledigt“ zeigt zuerst die letzten zehn Tickets, und auch die Backlog-Seite klappt erledigte Tickets eines Sprints ein. Board, Backlog, Zeitachse und „Mehr“ liegen als feste Leiste am unteren Rand, darüber schwebt ein Knopf zum Erstellen (auf der Ticketseite zum Kommentieren), und das Menü einer Karte öffnet sich groß von unten.
- Tickets am Handy: In Listen (Unteraufgaben, Verknüpfungen, Epics, Releases, „Meine Arbeit“, Sprint-Report) steht der Titel in einer eigenen Zeile, und ein Tipp irgendwo auf die Zeile öffnet das Ticket. Der Eingang ist viel kürzer: Aktionen, Kommentare und das Feld für Unteraufgaben erscheinen erst nach einem Tipp auf den Titel. In langen Dialogen bleiben „Erstellen“ und „Speichern“ immer sichtbar, die Suche wird beim Tippen breiter, und die schwebenden Knöpfe weichen beim Schreiben aus.
- Behoben: Am Handy machte ein verknüpftes Ticket mit langem Titel die Ticketseite breiter als den Bildschirm und Tausende Pixel hoch, sodass sich zum Beispiel „Details“ nicht mehr öffnen ließ. Auf der Projektübersicht und bei Releases ragten Teile über den Rand.
- Behoben: In der Zeitachse verdeckten die Meilenstein-Fähnchen die Monatsnamen und lagen beim Scrollen über der Spalte „Ticket“. Im Eingang saß „Fälligkeitsdatum“ zu weit oben in seinem Feld.
- Behoben: Live-Updates der Dev-Instanz kommen nicht mehr in offenen Tabs der Produktion an und umgekehrt (LUNORA-196).
- Behoben: Lunora hängt nicht mehr minutenlang, wenn mehrere Tabs offen sind. Live-Verbindungen belegen höchstens die Hälfte der Server-Threads und enden sofort, wenn ein Prozess neu startet (LUNORA-195).
- Tickets und Doku: In der Großansicht von Bildern zoomt jetzt Strg + Mausrad. Ist ein Bild vergrößert, scrollt das Mausrad hoch und runter, mit Shift seitlich (LUNORA-193).
- Einkaufszettel: Änderungen erscheinen sofort bei allen, die den Zettel offen haben, egal ob von der Seite, der Android-App, einem Rezept oder einem Assistenten. Ohne Live-Verbindung lädt die Seite weiter alle paar Sekunden nach (LUNORA-191).
- Doku: Jede Seite lässt sich als eigene Vorlage speichern und unter „Neue Seite“ verwenden. Umbenennen und löschen geht auf der Doku-Startseite; dieselben Vorlagen stehen auch bei neuen Notizen zur Wahl (LUNORA-192).
- Suche: „Als Frage an die KI“ beantwortet Fragen wie „Was war nochmal mit dem Login-Bug?“ aus Tickets, ihren Kommentaren und der Doku, mit Links zu den Quellen. Gelesen wird nur, was man selbst sehen darf, und nur auf Klick (LUNORA-190).
- KI-Chat: Das Mikrofon schreibt mit, was du sagst; der Text landet im Eingabefeld und lässt sich vor dem Senden korrigieren. Bis zu drei Bilder lassen sich per Knopf, Strg+V oder Ziehen mitschicken, zum Beispiel ein Screenshot für ein Ticket oder ein Rezeptfoto für den Einkaufszettel. Beides geht auch kostenlos über Cloudflare; mit eigenem Anbieter braucht das gewählte Modell Bilderkennung (LUNORA-189).
- Doku: „Mit KI zusammenfassen“ zeigt über einer Seite eine kurze Zusammenfassung, mit demselben Anbieter wie der KI-Chat. Nur wer sie anfordert, sieht sie, der Seitentext bleibt unverändert, und nach einer Änderung am Text verschwindet sie (LUNORA-188).
- Tickets: Neben „Mit KI zusammenfassen“ gibt es jetzt „Kommentare zusammenfassen“ (führt alle Kommentare zu einem zusammen, die Originale bleiben) und „Nächste Schritte“. Alle drei nutzen denselben Anbieter und dasselbe Modell wie der KI-Chat, also auch einen eigenen API-Key (LUNORA-187).
- KI-Chat: Unter „Anbieter“ lässt sich ein eigener API-Key eintragen (Google Gemini, OpenAI, Anthropic Claude, OpenRouter, Mistral oder Groq) und das Modell wählen. Der Chat läuft dann darüber statt über das gemeinsame kostenlose Kontingent. Der Key wird verschlüsselt gespeichert und nicht wieder angezeigt (LUNORA-186).
- KI-Chat: Unter `/assistant/` (Zauberstab in der Kopfzeile oder Strg+K) hilft ein Assistent beim Suchen und Anlegen. Er durchsucht Notizen, Doku, Termine, Tickets, Rezepte, Kontakte und mehr, liest Notizen und Tickets und legt auf Wunsch Aufgaben, Tickets, Termine und Notizen an oder füllt den Einkaufszettel. Löschen, teilen und anderen schreiben kann er nicht, und private Nachrichten durchsucht er nicht. Er läuft kostenlos über Cloudflare Workers AI mit einer festen Tagesgrenze (LUNORA-185).
- Android-App: Die Statusleiste oben ist auf Tablets mit Android 13 (z. B. Galaxy Tab S7+) nicht mehr blau, sondern hat die Farbe der Seite.
- Android-App: Lunora gibt es jetzt als eigene App (`android/`) mit zwei Widgets für den Startbildschirm. Das Einkaufszettel-Widget zeigt den eigenen Zettel, das Aufgaben-Widget die offenen Aufgaben; Abhaken geht direkt dort, auch ohne Netz, und wird später gesendet. Angemeldet wird über den Browser des Handys, damit auch Google und Passkeys funktionieren. Text und Links lassen sich aus anderen Apps an Lunora teilen.
- Handy und Tablet: Alle Seiten sind auf Handy- und Tabletgrößen (hoch und quer) geprüft und angepasst. Ticketseite, Backlog, Planning Poker, Vokabeln und Urlaubsplaner ragen am Handy nicht mehr über den Rand, lange Wörter und Links brechen überall um, und Feiertage, Urlaub und Geburtstage bleiben in der Monatsansicht in ihrem Tag. Auf Tablets zeigt die Zeitachse beim Scrollen weiter die Ticketnamen, der Backlog bricht Titel nicht mehr Buchstabe für Buchstabe um, und der Notiz-Editor passt auch quer neben die Liste. iPhone und iPad zoomen beim Antippen eines Textfelds nicht mehr in die Seite, und kleine Knöpfe lassen sich leichter treffen. Der Menü-Knopf erscheint nur noch, wenn die Navigation eingeklappt ist.
- Doku: Bilder auf einer Seite öffnen sich per Klick groß, mit derselben Ansicht wie bei Tickets: vorheriges und nächstes Bild, Zoom, Einpassen, Originalgröße und Herunterladen (LUNORA-184).
- Kalender: Die Knöpfe über dem Kalender sind bei mittlerer Fensterbreite nicht mehr abgeschnitten, sie rutschen dann in eine zweite Zeile (LUNORA-183).
- Doku und Notizen: Tabellenzellen (auch mehrere markierte), Absätze und Überschriften bekommen im Editor eine eigene Hintergrundfarbe. Die Zellfarbe steht in der Leiste, sobald der Cursor in einer Tabelle ist, und im Rechtsklickmenü, wo sie sich auch wieder entfernen lässt; „Formatierung entfernen“ nimmt auch die Absatzfarbe weg. Farbiger Text und farbige Flächen bleiben in der Leseansicht auch im dunklen Design lesbar, und das PDF zeigt Absatzfarben (LUNORA-182).
- KI-Assistenten: Das neue Werkzeug `docs_image_add` fügt Screenshots und andere Bilder (PNG, JPEG oder WebP, bis 8 MB) in eigene Doku-Seiten ein, am Ende oder unter einer bestimmten Überschrift. Dateien gehen wie bei Tickets über eine einmalige Upload-Adresse. Es gilt die Freigabe „Doku“ unter Einstellungen → Sicherheit (LUNORA-181).
- KI-Assistenten: Die Doku lässt sich jetzt ganz pflegen. Neue Werkzeuge verschieben Seiten (`docs_move`), legen sie in den Papierkorb und holen sie zurück (`docs_delete`, `docs_restore`) und verwalten Bereiche (`docs_space_save`, `docs_space_delete`). Es gilt weiter die Freigabe „Doku“ unter Einstellungen → Sicherheit (LUNORA-180).
- Doku: Neuer Bereich `/docs/` zum Dokumentieren der eigenen Arbeit, ähnlich wie Confluence. Bereiche (auf Wunsch je Projekt) sammeln Seiten in einem Baum mit Unterseiten; geschrieben wird im Notiz-Editor, gelesen in einer eigenen Ansicht mit Inhaltsverzeichnis. Es gibt Vorlagen für technische Doku, Anleitungen, Entscheidungen, Besprechungen und Changelogs, dazu PDF-, Word- und Markdown-Export. Auf jeder Ticketseite legt „Doku schreiben“ eine verknüpfte Seite an oder verknüpft eine vorhandene, und bei jedem Release erstellt „Changelog“ eine Seite aus seinen erledigten Tickets. Doku-Seiten stehen nicht mehr zwischen den persönlichen Notizen, sind in der Suche ein eigener Bereich, im Datenexport enthalten und lassen sich für KI-Assistenten freigeben (`docs_get`, `docs_create`, `docs_update`; zunächst gesperrt). Abschaltbar unter Administration (LUNORA-179).
- Tickets: Karten auf dem Board und Zeilen im Backlog zeigen das Release als kleines Badge, geplante normal und veröffentlichte gedämpft. Ein Klick darauf filtert die Ansicht nach diesem Release (LUNORA-178).
- Kopfzeile: Lunora nutzt jetzt den gemeinsamen App-Header (`.yf-header`) aus YFComponents (YFCOMP-5).
- Ticket-Seitenpanel: Das Detail-Panel rechts auf Board und Backlog zeigt jetzt auch die Anhänge eines Tickets (Bilder als Vorschaubilder, andere Dateien mit Symbol, inkl. Kennzeichnung „über KI-Assistent“ und Bildern an Kommentaren) sowie Upload per Auswahl, Drag-and-Drop oder Strg+V. Ein Klick auf ein Bild öffnet die bekannte Lightbox-Großansicht mit Zoom, Vor/Zurück und Schließen per Esc oder Klick außerhalb (LUNORA-176).
- KI-Assistenten: Das neue Werkzeug `ticket_attachment_delete` löscht einen Ticket-Anhang, etwa ein Bild am falschen Ticket. Es gelten dieselben Regeln wie auf der Ticketseite (eigener Anhang oder eigenes Ticket); der Verlauf zeigt „über KI-Assistent“ (LUNORA-177).
- Zeiterfassung: Wer kurz nach Mitternacht Zeit für „heute“ nachträgt, findet sie jetzt auch unter heute; vorher begann der Eintrag am Vortag und zählte unter Umständen zur Vorwoche (LUNORA-177).
- KI-Assistenten: `ticket_attachment_add` braucht kein Base64 mehr. Ohne `data_base64` gibt es eine einmalige Upload-Adresse (10 Minuten gültig) zurück, an die die KI die Bilddatei direkt schickt, z. B. mit `curl -T screenshot.png <Adresse>`. So lassen sich auch echte Screenshots anhängen, die als Base64 im Aufruf zu lang und fehleranfällig waren; Rechte, Formatprüfung und KI-Kennzeichnung bleiben gleich (LUNORA-175).
- KI-Assistenten: Das neue Werkzeug `ticket_attachment_add` hängt ein Bild (PNG, JPEG oder WebP, bis 8 MB) an ein Ticket, z. B. einen eigenen Screenshot zum Vergleich. Wie beim Hochladen auf der Ticketseite nur bei Tickets, die man sieht, mit Prüfung des echten Bildformats und im Verlauf als „über KI-Assistent“ markiert. Mit `comment` erscheint das Bild direkt unter einem neuen Kommentar; die Ticketseite zeigt Bilder unter Kommentaren jetzt allgemein an (LUNORA-174).
- YFComponents auf v0.6.0 aktualisiert: Formularfelder, die Seiten nachträglich einfügen (Dialoge, nachgeladene Bereiche), bekommen Dropdown und Picker jetzt von selbst. Eingebaute Texte der Felder gibt es auf Englisch, wenn die Seite englisch ist, und Farbwähler und Schieberegler zeigen auch per Skript gesetzte Werte richtig an (LUNORA-173).
- Dev-Instanz: Neben dem yfserver-Schriftzug oben links steht eine rote „DEV“-Plakette, auf allen Seiten einschließlich Anmeldung und Offline-Seite; auf sehr schmalen Handys weicht dafür der Name „Lunora“ neben dem Logo (YFSRV-4).
- Tickets: „Mit KI zusammenfassen“ unter dem Kommentarfeld fasst Ziel, Entscheidungen und offene Punkte eines Tickets zusammen und speichert das Ergebnis als Kommentar mit der Kennzeichnung „über KI-Assistent“. Nur auf Knopfdruck und höchstens alle 30 Sekunden pro Person; es läuft über das kostenlose Tageskontingent von Cloudflare Workers AI (`CLOUDFLARE_AI_ACCOUNT_ID`, `CLOUDFLARE_AI_API_TOKEN`, optional `CLOUDFLARE_AI_MODEL`) und ist ohne diese Einstellungen ausgeblendet. Die Datenschutzerklärung nennt den Dienst (LUNORA-172).
- Tickets: Neue Verknüpfungsarten „ist Duplikat von / hat Duplikat“ und „verursacht / wird verursacht von“, auf der Ticketseite und für KI-Assistenten. Wer ein Duplikat ohne Lösung schließt, schließt es als „Duplikat“. Eine Ticket-Kopie ist mit dem Original verknüpft („ist Klon von / wurde geklont als“). Die Verknüpfungen stehen nach Art gruppiert, im Datenexport mit ihrer Bezeichnung (LUNORA-166).
- Tickets: Neue Tickets starten je nach Typ mit einer Beschreibungsvorlage, etwa Bugs mit „Schritte zum Reproduzieren / Erwartet / Tatsächlich / Umgebung“ und Storys mit „Als … möchte ich … damit …“ samt Akzeptanzkriterien als Checkliste. Die Vorlagen lassen sich pro Projekt in der Projektübersicht unter „Beschreibungsvorlagen“ ändern oder abschalten, kennen die Platzhalter der Notiz-Vorlagen (`{{datum}}`, `{{kw}}` …) und werden nur eingesetzt, solange die Beschreibung leer ist (LUNORA-163).
- Ticketseite: Die Vorschläge im Feld „Verknüpfen“ werden erst beim Hineinklicken geladen. Die Seite wird dadurch gut halb so groß und baut schneller auf; der Server braucht weniger Speicher (LUNORA-162).
- Ticketseiten, Board und Backlog laden für die Auswahl „Verknüpfte Notiz“ nur noch die Titel statt aller Notizinhalte: Jede Ticketseite braucht auf dem Server ein Zehntel des Speichers und lädt rund ein Drittel schneller (LUNORA-162).
- Ticketseite: Neuer Aktivitäts-Tab „Alle“ zeigt Kommentare und Verlauf in einer Zeitleiste; der zuletzt gewählte Tab wird im Browser gemerkt und bleibt nach dem Kommentieren aktiv. „Zitieren“ an jedem Kommentar übernimmt ihn als Markdown-Zitat ins Kommentarfeld (LUNORA-135).
- Tickets beobachten: „Beobachten“ auf der Ticketseite und im Kontextmenü von Board und Backlog, die Beobachter stehen in den Details. Ersteller und Bearbeiter beobachten automatisch, wer kommentiert oder erwähnt wird ebenfalls; abbestellen bleibt bestehen. Statuswechsel, neue Kommentare, Bearbeiterwechsel und Anhänge landen gesammelt in einer Benachrichtigung pro Ticket, bis sie gelesen ist; eigene Änderungen lösen nichts aus. Abschaltbar unter Benachrichtigungen → Tickets, enthalten im Datenexport (LUNORA-97).
- Kontaktformular unter `/kontakt/`, auch ohne Konto nutzbar und in der Fußzeile verlinkt. Die Nachricht geht als E-Mail an den Betreiber und wird nicht gespeichert. Die Datenschutzerklärung nennt jetzt Ort und Dauer der Sicherungen, abonnierte Kalender und das Formular (YFSRV-32).
- Datenschutz: Neue Seite `/datenschutz/`, verlinkt in der Fußzeile. Nach Einwilligung zählt Google Analytics, welche Bereiche benutzt werden; übertragen wird nur ein allgemeiner Seitenname, nie Titel, Adressen oder Ticket-Schlüssel. Widerruf über „Cookie-Einstellungen“ in der Fußzeile (YFSRV-27).
- Ticket-Seitenansicht: Bei ganz nach oben gescrollter Seite scheinen die Symbole der Kopfzeile nicht mehr durch den geöffneten Slide-Over-Drawer (LUNORA-160).
- KI-Assistenten: `ticket_get` nennt jetzt die Anhänge eines Tickets, und das neue Werkzeug `ticket_attachment_get` zeigt angehängte Bilder wie Screenshots direkt im Assistenten. Es gelten dieselben Rechte wie beim Ticket; große Bilder werden vorher verkleinert, andere Dateien nur aufgelistet.
- Globale Suche: `/search/`, die Schnellsuche (Command Palette) und gespeicherte Suchen durchsuchen jetzt auch Retrospektiven (Titel, Karten und Action Items), Planning Poker (Sessions und Runden), Einkaufszettel (offene und abgehakte Artikel über eigene und geteilte Listen) sowie Gewohnheiten, jeweils hinter ihrem Feature-Flag (LUNORA-147).
- Notizen: Die Mehrfachauswahl-Leiste am unteren Rand der Seitenleiste (Shift-/Strg-Auswahl) bricht nicht mehr mit dem Ordner-Auswahlfeld aus dem Rahmen und ordnet Aktionen sauber an (LUNORA-155).
- Tickets: Beim Erstellen eines Tickets lässt sich jetzt direkt ein aktiver oder geplanter Sprint wählen, das Beschreibungsfeld startet spürbar höher, und die Erfolgsmeldung nennt den neuen Ticket-Schlüssel samt direktem „Ticket öffnen“-Link (LUNORA-156, LUNORA-157, LUNORA-158).
- Ticket-Seitenansicht: Der Detailbereich (Bearbeiter, Priorität, Story Points, Sprint, Labels) im Slide-Over-Drawer ist jetzt als aufgeräumte 2-Spalten-Karte mit einheitlichen Feldern gestaltet (LUNORA-159).
- Tickets: Das Story-Points-Feld zeigt ohne Schätzung jetzt einen kurzen Strich (`–`) statt des abgeschnittenen Platzhalters „Keine Schätzung“ (LUNORA-154).
- Ticket-Board & Backlog: Klick auf eine Ticket-Karte oder Backlog-Zeile öffnet auf Desktop-Bildschirmen rechts einen schnellen Slide-Over-Drawer (Split-View) mit direkter Bearbeitung von Titel, Status, Priorität, Bearbeiter, Story Points, Sprint, Labels, Beschreibung und Kommentaren (sofortige Synchronisierung der Karte links, `Esc`/Klick daneben zum Schließen, „Vollbild öffnen“, teilbarer `?ticket=KEY`-URL-State); auf schmalen Bildschirmen öffnet weiterhin die reguläre Detailseite (LUNORA-134).
- Echtzeit-Updates per Server-Sent Events (SSE): Retro-Boards (inkl. Canvas-Positionen & Live-Cursor), Chat-Nachrichten/Tipp-Anzeige und der Benachrichtigungs-Badge im Kopf nutzen bei aktivem Redis nun SSE über Redis Pub/Sub (`/events/stream/`, `/events/retro/<id>/`) mit `Last-Event-ID`-Replay, Keep-Alive-Heartbeats, `X-Accel-Buffering: no`, aktualisierter Nginx-/Gunicorn-Konfiguration und automatischem Polling-Fallback ohne Redis (LUNORA-125).
- Tickets: Der verknüpfte Pull Request steht jetzt mit Status und Button „PR öffnen“ oben auf der Ticketseite und mit Nummer auf der Board-Karte. PRs lassen sich von Hand verknüpfen und lösen. Neue Projekte brauchen ein GitHub-Repository; bei bestehenden weist die Projektübersicht darauf hin, wenn Repository oder Webhook fehlen (LUNORA-152).
- Tickets: Die Zeitachse zeigt Abhängigkeiten als Pfeile und hebt Terminkonflikte rot hervor. Bevor ein noch blockiertes Ticket auf „In Arbeit“ wandert, fragt Lunora nach, und der Dialog zum Sprint-Start nennt Blocker, die noch im Backlog liegen (LUNORA-141).
- Papierkorb: Verträge, Kontakte, Ausleihen, Lesezeichen, Wunschlisten, Retros, UML-Diagramme und Whiteboards landen beim Löschen jetzt 30 Tage im Papierkorb und lassen sich samt Inhalt wiederherstellen (LUNORA-148).
- Installierte App: Langes Drücken auf das App-Icon führt jetzt auch direkt zu Ticket-Board und Einkaufszettel. Abgeschaltete Funktionen tauchen dort nicht mehr auf (LUNORA-149).
- Ticket-Bereich auf dem Handy: Board, Backlog, Zeitachse und Ticketseite zeigen die Tickets jetzt schon auf dem ersten Bildschirm. Seltene Aktionen stecken hinter „…“, die übrige Navigation samt Projekten hinter „Mehr“. Filter (mit Anzahl der aktiven), Sprint-Leiste und Ticket-Details sind eingeklappt, die Details stehen direkt unter der Beschreibung, und Backlog-Zeilen haben Status, Priorität, Person, Fälligkeit und Punkte in einer Zeile (LUNORA-151).
- Offline-Seiten: Läuft die Anmeldung ab, speichert die installierte App die Login-Seite nicht mehr anstelle der eigentlichen Seite (LUNORA-143).
- Einkaufszettel: Offline abgehakte Artikel bleiben nicht mehr hängen, wenn der Server eine Änderung dauerhaft ablehnt; ein Hinweis nennt, wie viele nicht gespeichert wurden. Nach einer neuen Anmeldung werden wartende Änderungen mit frischem Token gesendet, und bei abgelaufener Sitzung gehen sie nicht mehr verloren (LUNORA-144).
- Planning Poker: Ein Doppelklick auf „Link kopieren“ lässt den Knopf nicht mehr dauerhaft auf „Link kopiert“ stehen (LUNORA-145).
- Datenexport: Die `LIESMICH.txt` nennt jetzt alle enthaltenen Dateien und Ordner, auch Verträge, Kontakte, Ausleihen und Ticket-Anhänge (LUNORA-146).
- Ticket-Kommentare: Auf Kommentare lässt sich mit 👍, ❤️, 🎉, 👀, 🚀 und 😄 reagieren. Die Reaktionen stehen mit Zähler unter dem Kommentar, ein Tooltip nennt die Personen, ein weiterer Klick nimmt die eigene Reaktion zurück (LUNORA-118).
- Retrospektive: Das Board lässt sich in beiden Modi (Spalten und Freie Fläche) als PNG oder SVG herunterladen. Auf Karten kann man mit 👍, ❤️, 🔥, 🎉 und 👀 reagieren, auch als Gast; auf verdeckte Karten anderer und nach Abschluss der Retro geht das nicht (LUNORA-119).
- Schnellere Ladezeiten: CSS- und JavaScript-Dateien werden in Produktion minifiziert ausgeliefert und sind zusammen gut ein Drittel kleiner (LUNORA-124).
- Reaktionen, Kommentare, Statuswechsel, Filter und Tabs aktualisieren die Seite an Ort und Stelle, ohne Neuladen und ohne dass die Scroll-Position springt (LUNORA-150).
- Planning Poker: Neues Werkzeug unter `/tools/poker/` für gemeinsame Live-Schätz-Sessions im Team inkl. Gast-Beitritt ohne Konto per Einladungslink, Kartendecks (Fibonacci, Modifiziert, T-Shirt), verdeckter Abstimmung, Aufdecken mit Durchschnitt/Median/Konsens/Ausreißern, Zuschauer-Modus, Ticket-Import aus Projekten/Sprints, 1-Klick-Übernahme der Story Points zurück ins Ticket sowie CSV- und Datenexport (LUNORA-126).
- Ticket-Board: Angehängte Bilder erscheinen optional als kompakte Cover-Vorschau oben auf den Kanban-Karten und lassen sich über „Cover ausblenden“/„Cover anzeigen“ im Board-Kopf ein- und ausblenden (LUNORA-136).
- Retro-Canvas: Live-Cursor werden jetzt pro Teilnehmer unter eigenem Cache-Key gespeichert statt über ein gemeinsames Dict, sodass gleichzeitige Updates mehrerer Teilnehmender sich nicht mehr gegenseitig überschreiben (LUNORA-121).
- PWA Service Worker: `js/base.js` wird jetzt beim Installieren in `APP_SHELL_URLS` vorab gecacht (LUNORA-122).
- Ticket-Board: Das Board hat jetzt auch in niedrigen Fenstern eine Mindesthöhe von 480 Pixeln, statt bis auf die Spaltentitel zusammenzuschrumpfen; die Seite scrollt dann (LUNORA-137).
- Retrospektive: Beim Anlegen lässt sich jetzt zwischen **Spalten** und **Freier Fläche** (Metro-Retro-Stil) mit 5 Light-/Dark-Mode-fähigen SVG-Vorlagen (Segelboot, Heißluftballon, Seestern, Wütend/Traurig/Froh, Leer) wählen; Haftnotizen lassen sich frei platzieren, einfärben, per Maus/Touch/Tastatur verschieben, übereinander gruppieren und live inkl. Teilnehmer-Cursorn synchronisieren. Vorlage und Bereiche lassen sich direkt über „Design“ anpassen, und in beiden Modi kann optional ein **Icebreaker** (mit Vorschlägen und Antworten aller Teilnehmenden) gesetzt werden (LUNORA-104).
- Ticket-Kommentare und -Beschreibungen: Personen mit Zugriff auf das Ticket lassen sich per `@benutzername` mit Autovervollständigung erwähnen, werden als Link-Chip gerendert und erhalten eine Benachrichtigung im Posteingang sowie per E-Mail/Web-Push nach Einstellung (LUNORA-96).
- Unteraufgaben als vollwertige Tickets: Unteraufgaben auf `/browse/<key>/` unterstützen jetzt eigenen Bearbeiter (Standard: Bearbeiter der Hauptaufgabe, inkl. Benachrichtigung und Sichtbarkeit in „Mir zugewiesen“/„Meine Tickets“), Teilen, Kommentare, Anhänge, Verknüpfungen, Labels, Priorität, Fälligkeit, Zeiterfassung und Verlauf; auf der Hauptaufgabe zeigt die Unteraufgaben-Liste Status, Priorität und Bearbeiter-Avatar, und „Mit Details“ öffnet einen Dialog zum Anlegen samt Beschreibung, Bearbeiter, Priorität und Fälligkeit (LUNORA-111).
- Gespeicherte Filter für Board, Backlog und Zeitachse: Aktuelle Filterkombinationen (Projekte, Suche, Person, Epic, Typ, Label, Priorität, Status, Release, Blockiert, Gruppierung) lassen sich unter einem Namen speichern, über die Seitenleiste oder über den Filtern per Soft-Navigation anwenden, umbenennen, löschen und optional als Standardansicht beim Öffnen des Boards festlegen (LUNORA-98).
- Tickets: Beschreibungen und Kommentare haben eine Werkzeugleiste (Überschrift, Fett, Kursiv, Code, Codeblock, Link, Listen, Zitat, Tabelle) mit Tastenkürzeln (Strg+B/I/E/K) und einer Vorschau. Codeblöcke mit Sprachangabe (```python, js, html, css, bash, json, sql …) werden farbig hervorgehoben und lassen sich kopieren und umbrechen; Markdown-Tabellen werden als Tabellen angezeigt, auf dem Handy seitlich scrollbar. Die Release-Notes lassen sich auf der Releases-Seite gerendert ansehen (LUNORA-112).
- Tickets: Story Points als Schätzung, jede ganze Zahl von 0 bis 100 (LUNORA-117). Sie lassen sich im Dialog, direkt auf der Ticketseite und im Backlog für mehrere Tickets auf einmal setzen und stehen auf Board-Karten und im Backlog. Sprint-Kopf, Backlog-Sprints und Sprint-Bericht zeigen die erledigten von allen Punkten; Burndown und Velocity lassen sich auf Punkte umschalten. Auch Verlauf, Kopieren, CSV, Datenexport und die KI-Werkzeuge kennen das Feld (LUNORA-95).
- Ticket-Board: Auch die Tickets im Backlog-Bereich unter dem Board haben jetzt das Rechtsklick-Menü (Öffnen, Status, Priorität, Papierkorb), zusätzlich „Ins Board“ mit Wahl der Spalte. Shift+F10 oder die Kontextmenü-Taste öffnen es per Tastatur (LUNORA-113).
- Ticket-Board: Der Backlog-Bereich unter dem Board hat keine eigene Scrollleiste mehr und wird so lang wie nötig. Bei vielen Tickets kommen zuerst 30, weitere laden beim Scrollen nach. Die Suche im Backlog durchsucht jetzt alle Tickets, nicht nur die geladenen (LUNORA-93).
- Ticket-Bereich: Auf dem Handy stehen die Projekt-Filter nicht mehr als lange Chip-Reihe über Board, Backlog und Zeitachse, sondern in einem Auswahlmenü, dessen Knopf die aktuelle Auswahl zeigt (LUNORA-94).
- Tickets: GitHub-Anbindung pro Projekt. Commits, Branches und Pull Requests mit einem Ticket-Schlüssel erscheinen am Ticket unter „Entwicklung“; auf Wunsch schiebt ein Merge nach `develop` die genannten Tickets auf „In Test“ und einer nach `main` auf „Erledigt“. Eingerichtet wird das in der Projektübersicht unter „GitHub“ (Webhook mit Secret) (LUNORA-102).
- Ticket-Board: Eine heruntergescrollte Spalte springt nach einer Änderung (Karte verschoben, Status, Kontextmenü, automatische Aktualisierung) nicht mehr nach oben (LUNORA-114).
- Ticketseite: Die Auswahl der Verknüpfungsart („blockiert“ …) ist so hoch wie das Schlüsselfeld und der Knopf daneben und sieht aus wie die übrigen Dropdowns; auf dem Handy liegen Feld und Knopf in einer Zeile (LUNORA-115).
- Tickets: Erledigungsgrund – ein Ticket lässt sich als „Duplikat“, „Wird nicht gemacht“ oder „Nicht reproduzierbar“ erledigen (Rechtsklick → Status setzen, auf der Ticketseite unter „Lösung“ oder per KI-Assistent). Solche Tickets erscheinen grau, zählen nicht zur Velocity und stehen in den Release-Notes unter „Nicht umgesetzt“; im Backlog unter „Erledigt“ lässt sich danach filtern (LUNORA-99).
- Tickets: Komponenten pro Projekt („Frontend“, „API“ …). Angelegt werden sie in der Projektübersicht, optional mit Standard-Bearbeiter, der neue Tickets der Komponente bekommt, wenn niemand gewählt ist. Gesetzt wird die Komponente im Ticket-Dialog, auf der Ticketseite, per Mehrfachauswahl oder Rechtsklick im Backlog und per KI-Assistent; Board und Backlog filtern danach, der Backlog gruppiert auf Wunsch nach Komponente (LUNORA-100).
- Tickets: CSV-Export und -Import. Im Backlog unter „CSV“ lässt sich die aktuelle Ansicht mit allen Filtern als CSV-Datei herunterladen (öffnet sich mit Umlauten in Excel). Über „Tickets importieren“ kommt eine CSV-Datei in ein Projekt: Spalten werden zugeordnet, jede Zeile wird vorab geprüft, unbekannte Bearbeiter, Labels, Epics, Komponenten oder Releases werden als Fehler gezeigt, und importiert wird nur, wenn alle Zeilen passen (LUNORA-103).
- KI-Assistenten (MCP): Komponenten lassen sich anlegen, umbenennen, mit Standard-Bearbeiter versehen und löschen; dazu gibt es Sprint-Berichte, Release-Notes als Markdown, Ticket-Kopien und Sterne. Die Ticket-Suche filtert jetzt auch nach Komponente, Person und Erledigungsgrund (LUNORA-116).
- Auswahlfelder: Alle Auswahlboxen in Lunora öffnen jetzt dasselbe eigene Dropdown wie die Ticket-Felder für Typ, Priorität und Status (aus YFComponents 0.4.0), mit Häkchen an der gewählten Option, Tastatursteuerung und ab 11 Einträgen einem Suchfeld (LUNORA-92).
- Ticket-Kontextmenüs (Board und Backlog): „Priorität setzen“ zeigt die Prioritäten mit denselben farbigen Symbolen wie die Auswahlbox (LUNORA-91).
- Ticket-Board: Ein Rechtsklick auf eine Karte öffnet ein eigenes Kontextmenü mit Öffnen, Status, Priorität, „Zurück ins Backlog“, Archivieren und Papierkorb; per Tastatur mit Shift+F10 oder der Kontextmenü-Taste (LUNORA-90).
- Ticket-Seitenleiste: Der „Mit Stern markieren“-Button neben einem Projekt ist jetzt ein kleines, dezentes Symbol statt eines großen runden Knopfs (LUNORA-89).
- Tickets: Seiten im Ticketbereich werden schon geladen, während die Maus auf einem Link ruht oder er angetippt wird, und der angeklickte Eintrag in Seitenleiste oder Tabs ist sofort markiert. Seitenwechsel fühlen sich dadurch deutlich schneller an (LUNORA-88).
- Tickets: Filter, Projekt-Chips, Tabs, Sortierung und die Links in der Seitenleiste wechseln die Ansicht ohne komplettes Neuladen der Seite. Board, Backlog, Zeitachse, Archiv, Projektseiten und Tickets tauschen nur den Inhalt, Zurück/Vor und die Scroll-Position funktionieren weiter, und bei langsamer Verbindung zeigt ein Balken oben den Ladestand (LUNORA-87).
- Ticket-Releases: Die Release-Seite eines Projekts und die Release-Auswahl am Ticket zeigen die neuesten Releases oben (noch nicht datierte zuerst), statt dass man zum neuesten ganz nach unten scrollen muss (LUNORA-86).
- Ticket-Seitenleiste: Projekte ohne eigenes Bild zeigen wieder ihr kleines Farbquadrat statt eines breiten Farbbalkens (LUNORA-85).
- Ticket-Kommentare: Aufzählungen mit Inline-Code werden wieder als normale Liste dargestellt, statt in schmale Spalten zu zerfallen (LUNORA-84).
- Tickets: Die Auswahlfelder für Typ, Priorität, Status und Label (Filterleisten, Sammelaktionen im Backlog, Ticket-Details und Erstellen-Dialog) sind jetzt eigene Dropdowns, die das farbige Typ-/Prioritäts-Icon, den Status-Punkt bzw. die Label-Farbe in jeder Option und im geschlossenen Feld zeigen – voll per Tastatur bedienbar (LUNORA-82).
- Board: Die Backlog-Leiste unter dem Kanban-Board behält ihre Scroll-Position, wenn ein Ticket ins Board gezogen wird oder sich das Backlog im Hintergrund aktualisiert, statt nach oben zu springen (LUNORA-83).
- Ticket-Anhänge: In der Großansicht lassen sich Bilder jetzt gezielt zoomen – mit +/−, „Einpassen“ und „100 %“, per Mausrad, Pinch-Geste oder Doppelklick – und vergrößert per Ziehen verschieben; beim Bildwechsel und Schließen wird der Zoom zurückgesetzt (LUNORA-81).
- Ticket-Board: Optionale WIP-Limits pro offener Spalte (über den „WIP-Limits“-Dialog am Board konfigurierbar, pro Konto gespeichert und im Datenexport enthalten) zeigen den Stand als `Anzahl / Limit` und heben überschrittene Spalten farblich hervor (LUNORA-57).
- Personenauswahl: Eigenes, durchsuchbares ARIA-Dropdown (`PersonSelect`) mit Profilbild/Initialen, Anzeigename und `@Benutzername` statt nativem `<select>` in Ticket-Details, Aufgabenformularen und Ausgaben (LUNORA-76).
- Sprint abschließen: Im Abschluss-Dialog (und über das MCP-Tool `sprint_complete`) lässt sich direkt ein neuer Sprint anlegen, optional sofort starten und alle offenen Tickets atomar mitnehmen (LUNORA-77).
- Ticket-Seitenleiste: Der Hover-Hintergrund von „Projekte“ reicht nicht mehr bis an den „Verwalten“-Link heran (LUNORA-80).
- Kanban-Board: Das Auf- und Zuklappen der Backlog-Leiste oder des Burndowns lässt die Spalten nicht mehr in der Höhe springen; das Board behält seine Höhe und die Seite wächst darunter bzw. darüber (LUNORA-79).
- Ticket-Details & MCP: Die Option „An Claude geben“ (`Task.assistant_assigned` und `assigned=claude`) wurde entfernt; historische Verlaufseinträge bleiben lesbar (LUNORA-78).

- Gemeinsame Formular- und UI-Komponenten (`YFComponents v0.3.0`) unter `app/static/yfserver/` synchronisiert, in `base.html` und im Service Worker eingebunden und an `lunora:soft-update` gekoppelt (YFSRV-2).

- Ticket verknüpfen: eigenes, durchsuchbares ARIA-Combobox-Dropdown im Lunora-Design statt nativer `<datalist>` – zeigt Typ-Icon, Schlüssel einmalig, gekürzten Titel und Status-Punkt, sortiert eigenes Projekt zuerst und blendet archivierte Tickets aus (LUNORA-75).
- Ticket-Anhänge: Bilder öffnen sich jetzt direkt in einer modalen Großansicht (Lightbox) mit Pfeil-/Tastatur-/Wischnavigation, Zoom, Download-Link und Fokus-Rückkehr statt in einem neuen Tab (LUNORA-74).
- Ticketseite: Titel und Beschreibung lassen sich für Bearbeiter per Klick direkt vor Ort (Inline-Edit) bearbeiten und per Soft-Submit speichern, ohne den Umweg über den Bearbeiten-Dialog (LUNORA-73).
- Ticket-Seitenleiste: Der Abschnitt „Projekte“ ist ein- und ausklappbar (Zustand wird gemerkt) und ein neuer Eintrag „Mit Stern markiert“ öffnet ein durchsuchbares Favoriten-Flyout für markierte Projekte und Tickets samt Übersichtsseite `/tickets/starred/` und Datenexport (LUNORA-72).
- Kanban-Board (`/tickets/`): Am Desktop bleibt das Board in der Bildschirmhöhe und die Spalten scrollen in sich (inkl. Auto-Scroll beim Ziehen), die Backlog-Leiste sitzt jetzt unter dem Board (LUNORA-71).

- Ticket-Beschreibungen und Kommentare rendern sicheres Markdown (Überschriften, Listen, Checklisten, Fettschrift, Kursiv, Codeblöcke, Links) und verlinken sichtbare Ticket-Schlüssel wie `LUNORA-12` automatisch auf `/browse/<key>/` (LUNORA-55).
- Ticket-Bereich: Labels lassen sich über einen eigenen Dialog in der Seitenleiste und direkt auf der Ticket-Detailseite anlegen und löschen; Vorlagen lassen sich auf `/browse/<key>/` speichern und im „Ticket erstellen“-Dialog verwenden; Tickets haben einen „Duplizieren“-Button (mit oder ohne Unteraufgaben, LUNORA-54).
- Zeitachse (`/tickets/timeline/`): archivierte Tickets werden ausgeblendet, die bekannte Filter- und Suchleiste (inkl. „Erledigte ausblenden“) steht bereit, Epics lassen sich ein- und ausklappen und Release- sowie Sprint-Grenzen erscheinen als ausblendbare Meilenstein-Linien (LUNORA-53).

- Board: Der Kopf ist deutlich kompakter. Die Projekt-Chips sind kleiner, der Sprint-Fortschritt steht in einer Zeile („54/60 erledigt“), der Burndown klappt direkt neben dem Sprintnamen auf, der Drag-and-Drop-Hinweis der Filterleiste steckt hinter einem Info-Symbol und die Backlog-Leiste ist schmaler (LUNORA-70).
- Backlog: Mit „Sortieren: Manuell (Rang)“ lassen sich die eigenen Tickets im Backlog und in jedem Sprint per Drag-and-Drop oder mit Alt+↑/↓ in eine feste Reihenfolge bringen (LUNORA-56).
- Tickets haben Anhänge: Screenshots, Logs und Dokumente lassen sich auf der Ticketseite auswählen, hineinziehen oder mit Strg+V einfügen. Bilder erscheinen als Vorschau, alles ist nur für Leute sichtbar, die das Ticket sehen, zählt zum Speicherplatz, kommt mit dem Ticket aus dem Papierkorb zurück und steht im Datenexport (LUNORA-59).
- Releases: Jedes Release hat „Release-Notes kopieren“ und einen Markdown-Download. Die erledigten Tickets stehen nach Typ gruppiert (Neue Funktionen, Aufgaben, Bugfixes …) mit Schlüssel und Titel darin, offene unter „Noch offen“ (LUNORA-58).
- Administration: Das Audit-Log zeigt auf dem Handy jeden Eintrag als kleine Karte (Ereignis und Zeit oben, Konto, Details und IP darunter) statt als seitwärts scrollende Tabelle (LUNORA-45).
- Notiz-Editor auf Handy und Tablet: Lange Titel brechen um, auf dem Handy stehen nur Anpinnen, Kommentare, Teilen und Erinnerung in der Kopfzeile und „⋯“ klappt die übrigen Aktionen auf, die Formatierungsleiste zeigt am Rand, dass sie weiterscrollt, und auf dem Tablet hochkant bekommt die geöffnete Notiz die volle Breite statt neben der Liste zu stehen. „x²“ und „x₂“ in der Leiste stehen wieder in einer Zeile (LUNORA-42).
- Einstellungen: Die Bereichs-Reiter brechen auf Handy und Tablet in mehrere Zeilen um, statt abgeschnitten zu werden (LUNORA-43).
- Aufgaben: Die Status-Filter brechen auf dem Handy in eine zweite Zeile um, „Erledigt“ und „Überfällig“ sind wieder zu sehen (LUNORA-44).
- Kalender auf dem Handy: Woche und 3 Tage zeigen drei Tage nebeneinander und blättern beim Wischen tageweise, die Uhrzeiten bleiben dabei stehen, die Woche öffnet beim heutigen Tag, und Termintitel bekommen zwei Zeilen statt „Termin …“ (LUNORA-41).
- Nachrichten auf Handy und Tablet: Auf dem Handy steht entweder die Unterhaltungsliste oder der offene Chat mit Zurück-Pfeil da, auf dem Tablet stehen Liste und Chat nebeneinander, und das Eingabefeld hat auf dem Handy eine eigene Zeile über den Knöpfen (LUNORA-38).
- UML-Editor und Whiteboard: Das Export-Menü bleibt auf Handy und Tablet ganz im Bild (LUNORA-36, LUNORA-37).
- Abgeschlossene Sprints haben einen Report: erledigte und verschobene Tickets, Abschlussquote, finaler Burndown und eine Velocity-Übersicht der letzten Sprints (aus dem Backlog verlinkt). Umbenannte Sprints behalten ihren Verlauf, Burndown und Report zählen ihre Tickets weiter richtig (LUNORA-52).
- Auf der Ticketseite lassen sich Bearbeiter, Priorität, Typ, Epic, Fälligkeit und Labels direkt in den Details ändern, ohne den Bearbeiten-Dialog; beim Verknüpfen schlägt das Feld passende Tickets nach Schlüssel und Titel vor (LUNORA-51).
- Im nach Projekt gruppierten Board gibt es pro Bahn wieder „+ Ticket erstellen“ und „Alle archivieren“; der Backlog-Bereich auf dem Board folgt den Board-Filtern und lässt sich durchsuchen (LUNORA-50).
- Board-Karten zeigen die Labels des Tickets, den Fortschritt der Unteraufgaben (z. B. „1/2“) und die Zahl der Kommentare (LUNORA-49).
- Board, Backlog und Archiv lassen sich zusätzlich nach Priorität, Release (auch „Ohne Release“), „Ohne Epic“ und im Backlog nach Status filtern; der Schnellfilter „Blockiert“ steht als Chip daneben, und die Status-Kacheln der Projektübersicht öffnen den Backlog mit genau diesem Status (LUNORA-48).
- Die Dev-Instanz hat eigene App-Icons mit roter „DEV“-Plakette (Favicons mit rotem Punkt), damit „Lunora-Dev“ auf dem Homescreen und im Browser-Tab nicht mit „Lunora“ verwechselt wird (LUNORA-63).
- Tickets zeigen bei Bearbeitern, Meldenden, Kommentaren und im Personenfilter das Profilbild statt nur der Initialen; die Fußzeile schmaler Board-Karten bricht um, statt über den Rand zu ragen (LUNORA-62).
- Die Dev-Instanz lässt sich unter Einstellungen → App als eigene App „Lunora-Dev“ neben „Lunora“ installieren
  (LUNORA-61).
- Handy: Das Profilmenü im aufgeklappten Menü ragt nicht mehr links aus dem Bildschirm, sondern nutzt wie die
  Benachrichtigungen die volle Menübreite (LUNORA-60).
- Ticket-Detailseite: Eigene Kommentare lassen sich dort bearbeiten und löschen, eine verknüpfte Notiz steht verlinkt
  in den Details, und das Startdatum folgt dem eingestellten Datumsformat (LUNORA-46).
- Ticket-Seiten aktualisieren sich ohne Neuladen: Kopfzeile, Beschreibung und Details der Ticketseite (auch nach
  Änderungen anderswo, z. B. durch Claude), die Sammelaktionen im Archiv (jetzt mit „Aufheben“) und die Releases
  (LUNORA-47).
- Ticket-Board auf dem Handy: fast bildschirmbreite Spalten mit Reitern („Offen 6 · In Arbeit 2 · …“) zum Springen,
  ein Verlauf am Rand der Ansichtsleiste zeigt, dass sie weitergeht, und auf dem Tablet passen alle fünf Spalten
  (LUNORA-39).
- Zeitachse auf dem Handy: Die Ticket-Spalte bleibt beim seitlichen Scrollen stehen, die Status-Spalte entfällt (die
  Balkenfarbe zeigt ihn), und die Ansicht öffnet bei „Heute“ (LUNORA-40).

- Neue Seite „Diese Woche“ (auch in der Befehlspalette): Termine, fällige Aufgaben und Tickets nach Tagen, Überfälliges
  und der Wochenfortschritt der Gewohnheiten, mit Blättern zur vorigen und nächsten Woche. Die wöchentliche
  Zusammenfassungs-Mail zeigt jetzt dieselbe Woche Tag für Tag statt nur der nächsten fünf Termine (LUNORA-35).
- Board: Ein aufklappbares Burndown-Diagramm im Sprint-Kopf zeigt die offenen Tickets pro Tag gegen die Ideallinie bis
  zum Sprint-Ende (ohne Enddatum nur den Verlauf), mit Werten beim Überfahren und als Tabelle (LUNORA-34).
- Ticket-Board mit Tastatur: j/k bzw. Pfeiltasten wechseln zwischen Tickets, h/l zwischen Spalten, Enter öffnet,
  1–5 setzen den Status, c legt ein neues Ticket an, / springt in die Suche und ? zeigt alle Kürzel (LUNORA-33).
- Nach einer Aktualisierung ohne Neuladen bleibt der Tastaturfokus auf einem Link jetzt dort, wo er war, statt auf
  einen anderen Link der Seite zu springen.
- Backlog: Mehrere Tickets lassen sich jetzt per Shift-Klick als Bereich auswählen (X wählt die Zeile mit dem Fokus,
  Esc hebt die Auswahl auf). Die Sammelleiste und das Rechtsklick-Menü können zusätzlich Labels hinzufügen oder
  entfernen und die Leiste die Priorität setzen; Änderungen an zehn oder mehr Tickets fragen vorher nach
  (LUNORA-32).
- Google Kalender: Die Termine der verbundenen Google-Kalender erscheinen jetzt in Lunora und lassen sich dort
  bearbeiten (Titel, Zeit, Ort), verschieben und löschen; die Änderung geht direkt an Google. Wurde ein Termin
  inzwischen in Google geändert, überschreibt Lunora ihn nicht, sondern lädt den aktuellen Stand und meldet das.
  Beim Anlegen und Bearbeiten von Terminen zeigt Lunora außerdem, mit welchen eigenen Terminen sich die gewählte
  Zeit überschneidet (LUNORA-31).
- Dashboard aktualisiert sich jetzt im Hintergrund (alle 15 Sekunden): Neue Aufgaben, Termine, Einkaufsartikel,
  Benachrichtigungen usw. erscheinen in den Widgets ohne Neuladen, auch wenn sie über einen KI-Assistenten (MCP)
  oder ein anderes Gerät entstanden sind. Eine Aktion in einem Widget (z. B. Aufgabe erledigen) aktualisiert
  jetzt auch Statistik, Aktivität und die übrigen Widgets. Während das Dashboard angepasst wird, pausiert die
  Aktualisierung; die gewählte Statistik-Ansicht (Woche/Monat) bleibt erhalten (LUNORA-30).
- Einkaufszettel aktualisiert sich jetzt auch ohne Teilen im Hintergrund (alle 10 Sekunden, geteilte Zettel
  weiterhin alle 5): Was du auf einem anderen Gerät oder über einen KI-Assistenten (MCP) einträgst oder
  abhakst, erscheint ohne Neuladen. Der Eingang mit den Aufgaben tut das wie die Ticketseiten bereits (LUNORA-29).
- Einstellungen → Sicherheit → KI-Assistenten: Lunora zeigt jetzt, welche Assistenten (z. B. Claude) zugegriffen
  haben und wann zuletzt, und listet die letzten Änderungen, die sie vorgenommen haben – mit Werkzeug,
  Ticket-Schlüssel und Ergebnis, auch abgelehnte Versuche. Jede ändernde Aktion über den MCP-Server steht
  außerdem im Audit-Log (neuer Filter „KI-Assistenten“ in der Administration). Ein Assistent lässt sich mit
  „Trennen“ aussperren und mit „Wieder zulassen“ freigeben (LUNORA-12).
- Kalender: Google Kalender lässt sich jetzt per OAuth2 in den Kalender-Einstellungen mit Schreibzugriff verbinden;
  beim Anlegen eines Termins kann dann zwischen Lunora und den verbundenen Google Kalendern als Ziel gewählt werden
  (LUNORA-15).
- Einstellungen → Sicherheit: Änderungen im Bereich „KI-Assistenten“ aktualisieren sich direkt ohne Sprung nach
  oben, und andere Einstellungs-Aktionen mit Seiten-Reload behalten die Scrollposition bei (LUNORA-19).
- Dashboard-Widget-Einstellungen: Auswahlfelder („Einträge“, „Pfeil öffnet“, „Zeitraum beim Öffnen“) sind im
  gleichen Control-Stil wie der Rest der Oberfläche gestaltet (LUNORA-21).
- Installierte App (PWA): Statusleiste übernimmt jetzt die Hintergrundfarbe der Webseite in Hell- und Dunkelmodus
  statt veralteter Manifest-Farben (`theme_color`/`background_color` im Manifest, frühes `<meta name="theme-color">`
  in Hex, `apple-mobile-web-app-status-bar-style` und `viewport-fit=cover`, LUNORA-28).
- MCP-Server: Die Werkzeuge für Kalender, Urlaubsplaner, Notizen und Wetter (`calendar_events_get`,
  `vacation_get`, `calendar_event_*`, `notes_search`, `note_*`, `weather_get`) sind entfernt, damit der Server
  weniger Werkzeuge anbietet (LUNORA-27). Die Bereiche verschwinden aus den KI-Assistenten-Einstellungen; Tickets
  lassen sich über MCP nicht mehr mit einer Notiz verknüpfen. Die Seiten in Lunora selbst bleiben unverändert.
- Ticketseiten auf Handy und Tablet: Die Ansichten-Leiste bleibt eine einzeilige, seitlich scrollbare Leiste;
  Backlog und Archiv zeigen Tickets bei wenig Platz als gestapelte Zeilen statt als gequetschte Tabelle; das
  Board zeigt eine Spalte pro Bildschirmbreite mit Einrasten; auf der Ticket-Detailseite passen alle fünf
  Status in eine Zeile, Kopf-Buttons, Verknüpfen- und Kommentarformular brechen sauber um.
- Ticket-Detailseite: Die Reiter Kommentare, Verlauf und Zeit wechseln ohne Neuladen der ganzen Seite; die
  Adresse und Zurück/Vor im Browser folgen, und neue Kommentare erscheinen ebenfalls ohne Neuladen.
- Suche im Header öffnet keine eigene Seite mehr: Ein Klick auf die Lupe klappt ein Suchfeld mit Animation
  aus, und beim Tippen erscheinen darunter wie bei einer Suchmaschine Vorschläge aus allen Bereichen (Notizen,
  Tickets, Termine, …). Enter öffnet den gewählten Vorschlag oder die volle Suche; Strg+K bleibt die
  Befehlspalette.
- Ticketseiten (Board, Backlog, Archiv, Zeitachse, Ticket) aktualisieren sich alle 10 Sekunden im Hintergrund:
  Tickets, die woanders angelegt oder geändert wurden (z. B. über den MCP-Server), erscheinen ohne Neuladen;
  Scrollposition, Auswahl und angefangene Eingaben bleiben erhalten.
- Profilmenü oben rechts zeigt jetzt das hinterlegte Profilbild (mit der Initiale als Fallback, wenn kein
  Profilbild gesetzt ist).
- Ticketliste im Eingang und Dashboard-Tickets-Widget: Zeilenhöhe, Zeilenabstand und Innenabstand vergrößert,
  damit Ticket-Schlüssel und Projekt-Badge sich nicht mehr berühren.
- Benachrichtigungen öffnen sich beim Klick auf die Glocke oben rechts jetzt direkt als Popup/Dropdown auf der
  aktuellen Seite – inklusive Filter („Ungelesen“ / „Alle“), Gelesen-Schalter und „Alle gelesen“ ohne
  Seitenwechsel; die volle Übersicht bleibt über „Alle Benachrichtigungen öffnen“ erreichbar.
- MCP-Server deckt das Ticketsystem vollständig ab: KI-Assistenten sehen das Board mit dem aktiven Sprint
  (`ticket_board_get`), alle Sprints (`sprints_get`), die Projektübersicht (`projects_get`) sowie Archiv,
  Verlauf und weitere Filter in `tickets_list`/`ticket_get`, und können Sprints anlegen, bearbeiten,
  starten, abschließen und löschen, Tickets zwischen Sprints und Backlog ziehen (`ticket_sprint` sowie
  `sprint` in `task_add`/`task_update`), erledigte Tickets archivieren oder wiederherstellen
  (`ticket_archive`), eigene Kommentare bearbeiten/löschen, Labels anlegen/löschen und Zeiten erfassen.
- Eigenes Rechtsklick-Kontextmenü im Backlog: Angehakte Tickets (oder das direkt rechtsgeklickte Ticket)
  lassen sich per Rechtsklick direkt in einen aktiven oder geplanten Sprint, zurück ins Backlog, auf einen
  anderen Status, eine andere Priorität, ein Epic/Release, ins Archiv oder in den Papierkorb verschieben.
- Sprints, Backlog-Drag-and-Drop und Ticket-Archiv: Neue Tickets landen standardmäßig im Backlog; im
  Backlog lassen sich echte Sprints mit Name, Ziel und Zeitraum – oder als unendlicher Sprint ohne
  Enddatum – anlegen, bearbeiten, starten und abschließen. Tickets werden per Drag-and-Drop (oder
  Auswahlmenü/Sammelaktion) zwischen Backlog und Sprints sowie aus dem Backlog-Bereich des Boards direkt
  auf eine Spalte gezogen. Das Board zeigt den aktiven Sprint inklusive einer eigenen „Erledigt“-Spalte,
  aus der sich fertige Tickets einzeln oder gesammelt archivieren lassen; archivierte Tickets verschwinden
  vom Board und bleiben unter `/tickets/archive/` („Archiv“ in der Seitenleiste) einsehbar und
  wiederherstellbar.
- Ein Board für alle Projekte: „Tickets“ öffnet jetzt direkt das Board mit den Tickets aller Projekte, jede
  Karte zeigt ihr Projekt. Projekt-Chips über dem Board, Backlog und Zeitachse blenden Projekte ein und aus,
  ein Klick auf ein Projekt in der Seitenleiste zeigt nur dieses. „Nach Projekt gruppieren“ teilt das Board
  in eine Zeile pro Projekt. Die Projektliste liegt unter „Projekte · Verwalten“, Übersicht und Releases
  eines Projekts bleiben eigene Seiten.
- Das Tickets-Widget im Dashboard lässt sich einstellen: Der Pfeil öffnet das Board (Standard) oder den
  Eingang.

- Projekte können ein eigenes Bild oder Logo bekommen (JPG, PNG oder WebP); es ersetzt das farbige Kürzel in
  der Seitenleiste und auf den Projektkarten. Festlegen beim Anlegen oder unter „Projekt bearbeiten“, wo sich
  jetzt auch die Farbe ändern lässt.
- Eingabefelder auf den Ticketseiten (z. B. „Projekt anlegen“) und das „⋮“-Menü der Vorlagen im Eingang
  passen jetzt zum Design.
- KI-Assistenten können über MCP jetzt fast alles im Ticketbereich: Projekte anlegen, umbenennen und
  löschen, Releases verwalten, Tickets verknüpfen und bei Tickets auch Bearbeiter, Teilen, Hauptaufgabe,
  Release und „An Claude geben“ setzen.
- Der Eingang sieht jetzt aus wie die Ticketseiten: gleiche Seitenleiste, Reiter für die Ansichten und
  schlichte Zeilen, deren Aktionen erst beim Überfahren erscheinen.
- Die alte Aufgabenseite heißt jetzt „Eingang“ und zeigt nur noch die Liste; das alte Board ist weg (das
  Board jedes Projekts liegt unter Tickets). Projekte in ihrer Seitenleiste führen in den Ticketbereich,
  angelegt, umbenannt und gelöscht werden sie dort.
- Tickets lassen sich an Claude geben: Claude erscheint dann als Bearbeiter, findet sie über das neue
  MCP-Werkzeug `tickets_list` und kann mit `ticket_comment` Kommentare schreiben (markiert als „über
  KI-Assistent“).
- In der Zeitachse lassen sich Balken eigener Tickets ziehen (Start und Fälligkeit verschieben) oder am
  rechten Rand verlängern; mit der Tastatur über Alt+Pfeiltasten.
- Releases pro Projekt: anlegen mit Datum, Tickets auf der Ticketseite oder im Backlog zuordnen,
  Fortschritt sehen und als veröffentlicht markieren.
- Tickets lassen sich verknüpfen: „blockiert“, „wird blockiert von“ und „hängt zusammen mit“. Die
  Ticketseite zeigt die Verknüpfungen von beiden Seiten, auf dem Board markiert ein Symbol Tickets, die
  noch von einem offenen Ticket blockiert werden.
- Die Zeitachse lässt sich in Wochen, Monaten oder Quartalen anzeigen, hat eine Legende und mehr Platz
  für die Balken; Start und Fälligkeit stehen jetzt im Tooltip.
- Die Projektübersicht zeigt klickbare Kacheln (führen in den gefilterten Backlog), die Epics mit
  Fortschritt und Verantwortlichen, „Bald fällig“ und die letzten Änderungen; Projekte lassen sich dort
  umbenennen und löschen. Die Startseite /tickets/ zeigt unter „Meine Arbeit“ alle eigenen offenen
  Tickets über alle Projekte.
- Backlog pro Projekt: Tabellen nach Epic gruppiert mit Fortschritt, Reiter Alle offenen, Meine,
  Überfällig und Erledigt, Sortierung und dieselben Filter wie das Board. Mehrere Tickets lassen sich
  auf einmal auf einen Status oder ein Epic setzen oder löschen.
- Neue Ticketseite: Status als Leiste zum Anklicken, Unteraufgaben mit Fortschritt, Kommentare,
  Verlauf und erfasste Zeit als Reiter, Details rechts. Bearbeiten und „Ticket erstellen“ öffnen einen
  Dialog mit Typ, Projekt, Status, Priorität, Bearbeiter, Epic, Start und Fälligkeit; er zeigt vorab die
  künftige Nummer. Der Verlauf hält jede Änderung fest, auch die über den KI-Assistenten. Kommentare
  gehen jetzt bei jedem Ticket, nicht nur bei zugewiesenen.
- Neues Board pro Projekt: vier Spalten (Offen, In Arbeit, In Review, In Test) mit Karten für Typ,
  Schlüssel, Epic, Priorität, Fälligkeit und Person. Ziehen ändert den Status, ebenso das Menü an jeder
  Karte; eine gestrichelte Spalte schließt Tickets ab. Filter nach Suche, Person, Epic, Typ und Label,
  neue Tickets direkt in einer Spalte.
- Aufgaben heißen jetzt Tickets. Unter /tickets/ liegen alle Projekte als Karten; jedes Projekt hat
  eine Seitenleiste mit Übersicht, Zeitachse, Board und Backlog, dazu Meine Tickets, Überfällig und
  Erledigt mit Zahlen. Alte Links auf /projects/… leiten weiter.
- Projekte haben eigene Seiten wie in Jira: Die Übersicht zeigt Status als Ring, erstellte und
  erledigte Tickets der letzten 14 Tage und die Epics mit Fortschritt. Die Zeitachse zeigt Epics und
  ihre Tickets als Balken über drei Monate, mit Heute-Linie. Tickets haben dafür ein optionales
  Startdatum, das auch Claude setzen kann. Status erscheinen überall als farbige Lozenges.
- Das Menü eines Projekts (Umbenennen, Löschen) passt wieder in die Seitenleiste und ist nicht mehr
  durchsichtig.
- Epics zeigen ihren Fortschritt („2/5“ in Liste und Board, Balken auf der Ticketseite). Das
  Aufgaben-Widget im Dashboard zeigt Ticketnummern und stellt Tickets in Arbeit, Review oder Test
  nach oben.
- Claude kennt die Tickets: Über den KI-Connector liest es ein Ticket per Schlüssel ganz
  („LUNORA-12“ mit Beschreibung, Unteraufgaben und Kommentaren), legt Tickets mit Projekt, Typ und
  Epic an und setzt sie auf In Arbeit, In Review, In Test oder Erledigt. Die Suche findet ein Ticket
  über seinen Schlüssel und öffnet direkt die Ticketseite.
- Das Board in den Aufgaben hat jetzt eine Spalte je Status (Offen, In Arbeit, In Review, In Test,
  Erledigt) und zeigt die Ticketnummer auf jeder Karte. Erledigte Tickets verschwinden aus dem Board;
  „Erledigte ansehen“ zeigt sie gesammelt in der Liste. Das eigenständige Kanban-Werkzeug entfällt,
  alte Kanban-Links führen zu den Aufgaben.
- Aufgaben werden zu Tickets wie in Jira: Listen heißen jetzt Projekte und haben einen Schlüssel
  (z. B. `LUNORA`), jede Aufgabe in einem Projekt bekommt eine feste Nummer wie `LUNORA-12`.
  Tickets haben einen Typ (Epic, Story, Aufgabe, Bug; Unteraufgaben gehören zum Projekt ihres
  Tickets), können einem Epic zugeordnet werden und durchlaufen die Stufen Offen, In Arbeit,
  In Review, In Test und Erledigt. Jedes Ticket hat eine eigene Seite unter `/browse/LUNORA-12/`
  mit Status, Details, Unteraufgaben und – bei Epics – allen Tickets darin.
- Administration: Kein gestrecktes, leeres Schalter-Feld mehr neben der rechten Spalte;
  „Sitzungen beenden“ steht jetzt unter den Schaltern, damit beide Spalten ähnlich lang sind.
- Administration: Die Schalter sind in Gruppen (Zugang, Kalender & Planung, Bereiche, Werkzeuge)
  sortiert, mit kürzeren Namen und kurzer Erklärung; die einzelnen Werkzeuge stehen als
  kompaktes Raster mit Symbol unter „Alle Werkzeuge“.
- Administration: Jedes Werkzeug (Gewohnheiten, Einkaufszettel, Wunschliste, Kontakte, Kanban, …)
  lässt sich einzeln abschalten. Ein abgeschaltetes Werkzeug verschwindet aus der Werkzeug-Übersicht,
  der Befehlspalette, dem Dashboard, der Suche, dem Teilen-Dialog und dem Zugriff für
  KI-Assistenten; seine Seiten melden „vorübergehend deaktiviert“, und seine Erinnerungen und
  Hintergrundjobs pausieren. Die Daten bleiben erhalten.
- Administration passt zur zentralen Anmeldung: Der Status zeigt Keycloak, ob der Passwort-Login
  nur noch Admins als Notzugang offensteht, die Zugangsgruppe und den KI-Connector. Die Konten
  zählen, wie viele mit dem yfserver-Konto verknüpft sind, und erklären, dass Admin-Rechte aus der
  Keycloak-Gruppe kommen. „Alle anderen ausloggen“ weist darauf hin, dass Keycloak-Sitzungen
  bestehen bleiben. Im Audit-Log sind Anmeldungen über das yfserver-Konto markiert, abgelehnte
  werden jetzt als fehlgeschlagene Anmeldung festgehalten.
- Kontakte & Verliehen: Auf jeder Kontaktkarte steht, was die Person gerade von dir hat oder du
  von ihr – mit Rückgabetermin und Hinweis, wenn er überschritten ist. „Verleihen oder leihen“
  öffnet das Eintragen mit der Person schon ausgefüllt, und in „Verliehen & geliehen“ führt der
  Name zum passenden Kontakt.
- Schulferien automatisch: Bei den Arbeits- und Schultagen (Einstellungen → Kalender) wählst du jetzt
  dein Bundesland, und Lunora lädt dessen Schulferien selbst (Quelle: OpenHolidays API, einmal pro
  Woche für dieses und nächstes Jahr). In den Ferien wird aus jedem Schultag ein Arbeitstag, genau wie
  bei einer selbst eingetragenen Ausnahme „Ferien“; eigene Ausnahmen gehen weiterhin vor.
- Ferien bei den Arbeits- und Schultagen: Trag deine Schulferien unter Einstellungen → Kalender als
  Ausnahme „Ferien“ ein. In dem Zeitraum wird aus jedem Schultag ein Arbeitstag, alle anderen Tage
  bleiben, wie sie sind. Der Kalender zeigt diese Tage als „Ferien“, und Urlaub kostet dort auch an
  den sonst schulischen Tagen einen Urlaubstag.
- Arbeits- und Schultage: Unter Einstellungen → Kalender legst du pro Wochentag fest, ob du arbeitest,
  in der Schule bist oder frei hast (z. B. Montag bis Mittwoch Arbeit, Donnerstag und Freitag
  Berufsschule), und trägst Ausnahmen wie Blockunterricht oder eine Samstagsschicht als Zeitraum ein.
  Der Kalender markiert jeden Tag, der von Montag bis Freitag Arbeit abweicht, und der Urlaubsplaner
  zieht Urlaub nur noch an Arbeitstagen ab; „Wochenende“ heißt dort jetzt „freie Tage“.
- KI-Assistenten können jetzt das Wetter abfragen: aktuelle Werte, die nächsten Stunden und Tage sowie
  Lunoras Unwetter-Einschätzung, für deinen Standardort, einen gespeicherten Ort oder jeden anderen Ort
  („Brauche ich morgen einen Schirm?“). Freischalten unter Einstellungen → Sicherheit → „KI-Assistenten“,
  dort steht „Wetter“ erst einmal auf „Kein Zugriff“; mehr als „Nur lesen“ gibt es dafür nicht.
- KI-Assistenten sehen jetzt auch deinen Urlaub: In der Terminübersicht stehen Urlaube und Feiertage
  aus dem Urlaubsplaner an den jeweiligen Tagen, und auf Nachfrage nennen sie Anspruch, verplante und
  übrige Urlaubstage sowie alle eingetragenen Urlaube eines Jahres. Das gehört zur Freigabe „Kalender“.
- KI-Assistenten: Claude oder Gemini können jetzt auch mit deinen Notizen arbeiten: suchen (auch nach
  #Tags), ganz lesen, neue anlegen (mit Überschriften, Listen, Checklisten, Tabellen und Tags) und Text
  unten an eine Notiz anhängen („Speicher mir das als Notiz“, „Was hatte ich zu X notiert?“).
  Freischalten musst du das selbst unter Einstellungen → Sicherheit → „KI-Assistenten“, dort steht
  „Notizen“ erst einmal auf „Kein Zugriff“.
- KI-Assistenten: Bei Aufgaben können Claude oder Gemini jetzt auch Titel, Beschreibung, Fälligkeit,
  Priorität, Liste und Labels ändern, Aufgaben löschen (sie landen im Papierkorb) und wiederkehrende
  Aufgaben anlegen („jeden Montag und Donnerstag Müll rausbringen“).
- KI-Assistenten: Claude oder Gemini können jetzt auch deinen Kalender nutzen: Termine eines Zeitraums
  anzeigen (eigene, Einladungen und abonnierte Kalender), neue eintragen (auch ganztägig, mehrtägig,
  mit Erinnerung oder als Serie), eigene Termine verschieben und löschen (sie landen im Papierkorb).
  Einladen kann der Assistent niemanden. Freischalten musst du das selbst unter Einstellungen →
  Sicherheit → „KI-Assistenten“, dort steht „Kalender“ erst einmal auf „Kein Zugriff“.
- KI-Assistenten: Claude oder Gemini können jetzt auch mit deinen Aufgaben arbeiten: anzeigen (alle
  offenen, heute fällige, die nächsten Tage, überfällige oder zuletzt erledigte), neue anlegen (mit
  Fälligkeit, Priorität, Liste oder als Unteraufgabe), abhaken und verschieben („Was steht heute an?“,
  „Erinnere mich Freitag ans Altpapier“). Freischalten musst du das selbst unter Einstellungen →
  Sicherheit → „KI-Assistenten“, dort steht „Aufgaben“ erst einmal auf „Kein Zugriff“.
- Wunschlisten: eBay-Artikel bekommen jetzt Titel, Preis, Bild und Zustand. eBay blockiert das Abrufen
  seiner Seiten, Lunora fragt deshalb die offizielle eBay-Schnittstelle (dafür braucht der Server
  eBay-Zugangsdaten). eBay-Links werden außerdem auf die Artikelnummer gekürzt, sodass derselbe
  Artikel nicht doppelt auf die Liste kommt.
- KI-Assistenten: Claude oder Gemini können jetzt auch deine Wunschlisten anzeigen, neue anlegen,
  Produkte per Link daraufsetzen („Setz diesen Kopfhörer auf meine Geburtstagsliste“) und wieder
  entfernen. Wer etwas schenkt, bleibt dabei geheim. Freischalten musst du das selbst unter
  Einstellungen → Sicherheit → „KI-Assistenten“, dort steht „Wunschlisten“ erst einmal auf „Kein Zugriff“.
- Fix: KI-Assistenten erreichen Lunora jetzt auch unter `/mcp` ohne Schrägstrich am Ende. Claude ruft
  die Adresse so auf, die Verbindung scheiterte deshalb. Außerdem fragt Claude beim Anmelden jetzt nur
  noch nach dem Scope `openid`; vorher verlangte es alle Scopes des Keycloak-Realms, und Keycloak lehnte ab.
- KI-Assistenten: Claude oder Gemini können jetzt deinen Einkaufszettel anzeigen, Artikel daraufsetzen
  und abhaken, etwa per Sprache: „Setz Milch und Eier auf den Einkaufszettel.“ Lunora bietet dafür
  einen MCP-Server unter `/mcp` an, die Anmeldung läuft über dein yfserver-Konto (Keycloak).
  Geteilte Zettel funktionieren auch. Admins schalten den Zugang unter „Administration“ ein (Standard: aus).
  Unter Einstellungen → Sicherheit → „KI-Assistenten“ legst du selbst fest, was Assistenten dürfen:
  kein Zugriff, nur lesen oder lesen und ändern. Dort steht auch die Adresse für den Connector.
- Fix: Im Wochenplan der Rezepte ragten die Auswahlfelder „Rezept …“ über die Tageskacheln hinaus und
  überlappten sich, sobald ein Rezept einen langen Titel hatte. Sie bleiben jetzt in ihrer Kachel
  und sehen aus wie die übrigen Eingabefelder.
- Rezepte: Der Kochmodus beginnt jetzt mit einer Übersicht „Das brauchst du“: alle Zutaten groß als
  Kacheln, jede mit einem passenden Bild (🥚 bei Eiern, 🧅 bei Zwiebeln …) und der Menge fett davor,
  so dass man vom Herd aus auf einen Blick sieht, was bereitliegen muss. Auch unter den einzelnen
  Schritten erscheinen die Zutaten so, und die Zutatenliste der normalen Rezeptansicht zeigt die
  Bilder ebenfalls. Auf dem Handy stehen zwei Kacheln nebeneinander.
- Design: Die Rechtsklick-Menüs in Nachrichten, Notizen und im Urlaubsplaner gleiten jetzt wie die
  übrigen Menüs weich herein und blenden beim Schließen an Ort und Stelle aus. Mit reduzierter
  Bewegung bleibt es ohne Animation.
- Design: Verschwindet eine Statusmeldung (z. B. „Gespeichert“), rücken die übrigen jetzt weich
  nach, statt zu springen. Auf dem Handy, wo die Meldungen unten stehen, gleiten sie von unten
  herein. Zeigst du auf eine Meldung oder steht der Fokus darin (etwa auf „Rückgängig“), bleibt sie
  stehen, bis du weitergehst. Mit reduzierter Bewegung erscheinen und verschwinden sie ohne Animation.
- Design: Was du ohne Neuladen speicherst (z. B. eine Aufgabe abhaken, etwas auf die
  Einkaufsliste setzen, eine Gewohnheit abhaken), blendet jetzt weich vom alten in den neuen Stand
  über, statt hart zu springen. Mit reduzierter Bewegung in den Systemeinstellungen bleibt es ohne
  Übergang.
- Design: Menüs (Konto, Aufgaben-Optionen, Export) gleiten beim Öffnen weich herein und blenden
  beim Schließen aus. Dialogfenster wie „Termin bearbeiten“, die Befehlspalette oder der Kochmodus
  blenden samt abgedunkeltem Hintergrund weich ein und aus. Mit reduzierter Bewegung in den
  Systemeinstellungen bleibt es ohne Animation.
- Design: Alle aufklappbaren Bereiche (z. B. „Kontakt hinzufügen“, „Bearbeiten“, Statistiken,
  Kommentare und Teilen) sehen jetzt überall gleich aus, mit einem Pfeil, der sich beim Öffnen
  dreht, und klappen weich auf und zu. Wer in den Systemeinstellungen weniger Bewegung wünscht,
  bekommt sie ohne Animation.
- Design: Lunora nutzt jetzt das gemeinsame yfserver-Design-System v2 (Geist-Schrift, ruhige
  Karten mit feinen Haarlinien, dezentes oberes Seitenlicht, klassische Kopfzeile mit
  `yfserver.`- und Lunora-Logo sowie Fußzeile). Die Farben sind neutral; bei der Darstellung wählst
  du nur noch den Farbmodus (Hell/Dunkel/System).
- Verliehen & geliehen: Ein neues Werkzeug hält fest, wer was von dir hat und was du von wem
  geliehen hast, mit Datum und optionalem Rückgabetermin. Die Person schlägt Lunora aus deinen
  Kontakten vor. Am Rückgabetag kommt eine Erinnerung (Inbox, E-Mail, Push); mit „Zurück“ wandert
  der Eintrag ins Archiv. Einträge tauchen in der Suche und im Datenexport auf.
- Kontakte & Geburtstage: Ein neues Werkzeug hält Name, E-Mail, Telefon, Adresse, Notizen und den
  Geburtstag fest – auch ohne Geburtsjahr. Geburtstage stehen im Kalender und im Kalender-Abo, die
  nächsten 30 Tage oben auf der Seite, und Lunora erinnert am Tag oder bis zu einer Woche vorher
  (Inbox, E-Mail, Push). Kontakte lassen sich als vCard importieren und exportieren und tauchen in
  der Suche auf. Das Dashboard-Widget „Nächste Geburtstage“ zeigt, wer als Nächstes dran ist.
- Notizen: Wird eine @-Erwähnung beim gemeinsamen Bearbeiten ausgeschnitten und wieder
  eingefügt, bekommt die erwähnte Person nur noch eine Benachrichtigung.
- Aufgaben: Lunora merkt sich, wann eine Aufgabe erledigt wurde. Jahresrückblick und
  Wochenzusammenfassung zählen eine Aufgabe dadurch in dem Zeitraum, in dem sie abgehakt wurde –
  nicht mehr in dem, in dem sie zuletzt bearbeitet wurde. Für schon erledigte Aufgaben gilt die
  letzte Änderung als Erledigt-Zeitpunkt.
- Anmeldung: Wer sich zentral abmeldet (z. B. im Portal), wird auch in Lunora abgemeldet
  (OIDC Back-Channel Logout).
- Anmeldung: Mit `OIDC_ONLY=true` gibt es nur noch den zentralen Login. Passwort und Passkey
  bleiben Administratoren als Notfall-Login, Registrierung und Passwort-Reset führen zum Login.
- Anmeldung: „Mit yfserver-Konto anmelden“ meldet über den zentralen Login (Keycloak) an. Ein
  bestehendes Konto wird beim ersten Mal über die bestätigte E-Mail-Adresse verknüpft, die
  Abmeldung beendet auch die zentrale Sitzung. Der Passwort-Login bleibt verfügbar.
- Retro: Die Übersicht filtert nach „Laufend“, „Abgeschlossen“ und „Von anderen“, jeweils mit
  Anzahl.
- Retro: Die Moderation lässt sich in den Einstellungen an eine andere teilnehmende Person mit
  Lunora-Konto abgeben. Die Retro gehört danach ihr – mit Phasen, Einstellungen und
  Einladungslink –, und die bisherige Erstellerin bzw. der bisherige Ersteller macht normal mit.
- Retro: In den Einstellungen entfernt die Erstellerin bzw. der Ersteller der Retro ausgewählte
  Teilnehmende, etwa doppelte Gäste. Ihre Karten bleiben ohne Namen stehen, ihre Stimmen und
  Bewertungen fallen weg; wer den Einladungslink noch hat, kann wieder beitreten, bis er erneuert
  wird.
- Retro: Der Timer lässt sich mit „+1“ um eine Minute verlängern (ein abgelaufener startet damit
  neu). Läuft er ab, ertönen bei allen drei kurze Pieptöne und die Anzeige blinkt kurz auf – der
  Ton kommt, sobald man einmal auf die Seite geklickt oder getippt hat, weil Browser vorher
  keinen Ton erlauben.
- Retro: Zum Abschluss bewerten alle (auch Gäste), wie sehr sich die Retro gelohnt hat – von 1
  „Verschwendete Zeit“ bis 5 „Sehr wertvoll“. Das Ergebnis (Durchschnitt und Verteilung) sieht
  man erst nach der eigenen Bewertung, und nie, wer was gegeben hat. Notiz und Datenexport
  enthalten den Durchschnitt.
- Retro: „Folge-Retro anlegen“ (in den Einstellungen und auf der Zusammenfassung) dupliziert eine
  Retro mit ihren Spalten und Einstellungen, aber ohne Karten, Stimmen und Actions. Der Titel zählt
  die letzte Zahl hoch („Sprint 47“ → „Sprint 48“), und beim Sammeln stehen die Actions der
  alten Retro daneben. Teilnehmende kommen über einen neuen Einladungslink dazu.
- Retro: Die Spalten lassen sich anpassen. Über das Menü im Spaltenkopf benennt die Erstellerin bzw.
  der Ersteller der Retro eine Spalte um, gibt ihr eine andere Farbe, verschiebt sie, löscht sie
  samt Karten oder fügt rechts daneben eine neue ein (bis zu sechs Spalten, eine bleibt immer).
- Retro: Besprochene Themen werden abgehakt. Wer die Retro leitet, hakt ein präsentiertes Thema
  automatisch ab, sobald es weitergeht, und kann jedes Thema auch von Hand ab- oder wieder
  anhaken. Abgehakte Karten treten zurück, und die Leiste zählt mit, wie viele Themen schon
  besprochen sind.
- Retro: Eine neue Retro knüpft an eine frühere eigene an (beim Anlegen ist die neueste
  vorausgewählt, änderbar in den Einstellungen). Beim Sammeln stehen deren Actions daneben und
  alle Teilnehmenden haken sie gemeinsam ab; als Aufgabe übernommene Actions zeigen den Stand der
  Aufgabe. Auch die Actions der laufenden Retro lassen sich abhaken.
- Retro: Karten lassen sich nur noch beim Sammeln bearbeiten oder löschen und Gruppen nur beim
  Gruppieren auflösen – auch der Server prüft das jetzt, sodass niemand eine Karte nach der
  Abstimmung ändert oder Stimmen zwischen Gruppen verschiebt. Verdeckte Karten anderer kann auch
  die Erstellerin bzw. der Ersteller der Retro nicht mehr ungesehen ändern.
- Retro: Ab dem Gruppieren steht unter jeder Karte (auch gruppierten und der präsentierten), wer sie
  geschrieben hat – außer bei anonymen Retros.
- Retro: Aus den Maßnahmen werden Actions mit Titel und Beschreibung. Alle in der Retro können sie
  anlegen, bearbeiten und jemandem zuweisen (auch Gästen); als Aufgabe übernommen, landet die
  Beschreibung mit in der Aufgabe.
- Retro: Wer über die Stimmen einer Karte fährt, sieht, wer dafür gestimmt hat – sobald die
  Stimmen sichtbar sind und die Retro nicht anonym ist.
- Aufgaben: Aufgaben und Unteraufgaben können eine Beschreibung haben (beim Anlegen unter
  „Weitere Optionen“ und im Bearbeiten-Dialog). Ein Klick auf den Titel klappt die Aufgabe auf
  und zeigt lange Titel vollständig sowie die Beschreibung; ein Symbol kennzeichnet Aufgaben mit
  Beschreibung. Die globale Suche findet auch Text aus Beschreibungen.
- Werkzeuge: Retrospektiven wie in Kollabe – Karten sammeln (verdeckt), gruppieren, mit Punkten
  abstimmen und besprechen, wobei die Erstellerin bzw. der Ersteller eine Karte für alle als
  Popup präsentiert. Grenzen für Karten und Stimmen, Timer, anonyme Karten und ein
  Einladungslink, über den auch Gäste ohne Lunora-Konto mitmachen. Maßnahmen lassen sich als
  Aufgabe übernehmen, die ganze Retro als Notiz speichern.
- Lesezeichen: Export aller Lesezeichen als HTML-Datei, die jeder Browser (und Lunora selbst)
  wieder einlesen kann.
- Suche: `nach:2026-10-01` und `vor:31.10.2026` grenzen Notizen, Termine, Aufgaben, Lesezeichen
  und Urlaub auf einen Zeitraum ein. Gespeicherte Suchen melden sich auf Wunsch (Glocke am Chip)
  im Posteingang, sobald neue Treffer dazukommen.
- Notizen: Aufgaben und Termine lassen sich mit einer Notiz verknüpfen (Aufgabe bearbeiten bzw.
  Termindetails); die Notiz zeigt unten „Verknüpft mit …". Aufgaben aus der Checkliste einer
  Notiz sind automatisch mit ihr verknüpft.
- Dashboard: neues Widget „Gespeicherte Suchen" mit deinen gespeicherten Suchen als Chips.
- Lesezeichen: Eine schon gespeicherte Adresse wird nicht noch einmal angelegt, und unter „Nicht
  erreichbar" lassen sich alle toten Links auf einmal löschen.
- Befehlspalette: Seiten, die du zuletzt darüber geöffnet hast, stehen beim nächsten Öffnen oben.
- Einstellungen: Die Wochenübersicht lässt sich unter Benachrichtigungen jederzeit als Vorschau
  per E-Mail schicken.
- Lesezeichen: Import aus dem Browser (HTML-Export von Firefox, Chrome, Edge oder Safari), Ordner
  werden zu Tags. Lunora prüft gespeicherte Links einmal pro Woche und markiert Seiten, die nicht
  mehr antworten; ein Filter „Nicht erreichbar" zeigt sie gesammelt.
- Suche: Suchen lassen sich speichern und erscheinen als Chips über der Suche. Die Befehlspalette
  (Strg+K) zeigt beim Tippen direkt passende Treffer aus allen Bereichen, und mit `!a`, `!t` oder
  `!n` vor dem Text legt sie gleich eine Aufgabe, einen Termin oder eine Notiz an.
- Wochenübersicht: blickt jetzt auch auf die letzte Woche zurück – erledigte Aufgaben, neue
  Notizen, abgehakte Gewohnheiten und dein Anteil an geteilten Ausgaben.
- Lesezeichen (Werkzeuge): eine eigene Seite für alle Lesezeichen mit Tags, Suche und Tag-Filter,
  Bearbeiten und Löschen. Beim Hinzufügen liest Lunora Titel und Beschreibung von der Seite selbst
  (ein leerer Name wird damit gefüllt). Bis zu 200 Lesezeichen; das Dashboard-Widget zeigt die
  ersten 24 und verlinkt auf die Seite.
- Globale Suche: findet jetzt auch Lesezeichen, Rezepte, Kanban-Boards (samt Karten), Wunschlisten,
  Verträge und Ausgabengruppen. Überall gilt die Suchsyntax der Notizen (alle Wörter,
  „Phrasen", -Ausschluss, #tag), Treffer sind hervorgehoben, Bereiche ohne Treffer werden
  ausgeblendet und lassen sich über Filter-Chips einzeln mit mehr Treffern anzeigen. Termine führen
  direkt zur Termin-Seite.
- Notes: hint boxes (Info, Tipp, Warnung) and collapsible sections, in the editor and in every export.
- Notes: record voice notes right in the editor; audio files play inline.
- Notes: focus mode – only the page, full screen, with the line you write kept in the middle.
- Notes: own templates may contain {{datum}}, {{wochentag}}, {{uhrzeit}}, {{kw}}, {{jahr}} and
  {{titel}}, filled in when a note is created; such notes are named after the template.
- Notes: "Frage :: Antwort" lines become flashcards in the vocabulary trainer with one click.
- Notes: import an article from a web address (new-note dialog or share menu), without ads or menus.
- Calendar: "Notiz anlegen" on an appointment creates a meeting note with agenda and to-dos,
  shared with everyone taking part and linked to the appointment.
- Verträge & Abos (Werkzeuge): contracts and subscriptions with their cost, minimum term and notice
  period. Lunora adds up the monthly and yearly cost per category, shows until when each contract
  can still be cancelled and sends a reminder (inbox, e-mail, push) before every deadline.
- Lunora Wrapped: your year in numbers – tasks done, time tracked, notes, appointments, messages,
  habits, meals, shared expenses and more – as slides, from the command palette ("Jahresrückblick").
- Whiteboard templates: a new board can start as a retrospective, kanban, mind map, SWOT analysis
  or week plan instead of empty.
- Arrows and lines that start or end on a shape stay attached: move or resize the shape and they
  follow, also for everyone else on a shared board.
- Pictures on whiteboards: insert a JPG, PNG or WebP with the image button or drag it onto the board;
  it can be moved and resized like a shape and is part of the PNG/SVG export.
- Laser pointer for whiteboards (K): a short glowing trail to point at things, visible to the others
  on a shared board as well.
- Tagesnotiz: one click (calendar icon in the notes list, or the command palette) opens today's note,
  prepared with today's appointments, the tasks due today and a link to the previous daily note.
- Note reminders: the bell in a note's header reminds you of the note at a chosen time, in the inbox
  and by e-mail or push if switched on. Reminders are personal, also on shared notes.
- "Checkliste als Aufgaben": a button in the note header turns the note's open checklist items into
  tasks, keeping their due dates; items that already exist as open tasks are skipped.
- Presentation mode for notes: every heading (level 1 or 2) and horizontal line starts a new slide,
  shown full screen and moved through with the arrow keys or a swipe.
- Wish lists can be shared with other Lunora users. They see the list and can reserve an item with
  "Ich schenke das", so nothing is bought twice; the other people on the list see what is taken,
  but the list's owner never does, so the gift stays a surprise.
- Price alert for wish list items: set a target price and Lunora checks the shop about twice a day,
  sending a notification (inbox, e-mail, push) as soon as the price drops to the target.
- Wish list items have a priority ("Muss haben", "Normal", "Wäre schön"), sort by it and show a
  "Muss haben" subtotal; every item with more than one recorded price shows a small price chart.
- Notizgraph: a new page (graph icon in the notes list's folder row, or the command palette)
  draws your notes as a network of the `[[`-links between them. Hovering or focusing a note
  highlights its neighbours, a click opens it, nodes can be dragged and the view zoomed and panned.
  Notes without links stay hidden unless you switch them on.
- The installed app now shows the number of unread notifications on its icon (where the browser
  supports app badges), and a dot as soon as a push notification arrives.
- Share to Lunora: once Lunora is installed as an app (Android, or Chrome/Edge on the desktop),
  it appears in the system's share menu. Whatever you share – a link, a text, a page – opens
  "In Lunora ablegen", where one tap turns it into a note, a task, a bookmark, a recipe import or
  a wish list item. The page also opens from the command palette for pasting a link by hand, and
  takes `#title=…&text=…&url=…` in its address for iOS shortcuts or a bookmarklet.
- Wish lists: a button refreshes every item's price at once, each item keeps a price history since
  it was added and shows how much more or less expensive it got, and quantity can be changed with
  plus/minus buttons without opening "Bearbeiten".
- Sticky notes on whiteboards: the new tool (N) puts a colored note on the board that you type into
  directly; the text wraps inside, and the note can be moved, resized and recolored like a shape.
- Notes can carry tags ("Tags hinzufügen" below the title). Tags are your own, also on notes shared
  with you; "#tag" in the notes search or the global search filters by them, and the tags appear as
  quick filters above the folder tree.
- Checklist items in notes can get a due date ("Fällig am …" next to the checklist button, or
  Alt+Shift+D); overdue items are marked red, and the date appears in PDF, Word, Markdown and on
  public links.
- Recurring tasks can end: "Endet am" stops the series after a date, "Noch … Mal" after a number of
  occurrences.
- Shared expenses can be downloaded as a PDF statement with everyone's balance, who pays whom to
  settle up and the list of all expenses.
- New dashboard widget "Letzte Aktivität": the latest changes in your notes, tasks and chats in one
  list.
- The shopping list suggests your recipes whose ingredients are mostly on the list already, with
  what is still missing.
- Single calendar events can be downloaded as an .ics file from their detail page.
- Vocabulary: the answer side and every word in a list can be read aloud by the browser.
- The focus timer counts your units over the last seven days and shows how many days in a row you
  have focused.
- Kanban boards (Werkzeuge → Kanban-Board): your own columns and swimlanes, cards with
  description, color, due date and someone responsible, moved by drag and drop or Alt+arrow keys.
  Columns can have a card limit (WIP) that turns red when exceeded. Boards can be shared; members
  edit everything, see the others' changes within a few seconds and get an inbox note when a card
  is assigned to them.
- Shared note folders: "Teilen" on a folder shares every note in it and its subfolders, including
  notes put there later, as reader or editor. The folder shows up in the other person's note list,
  editors can add their own notes for everyone, and moving a note out of the folder unshares it.
- Whiteboards can go fullscreen from the toolbar, and on phones the drawing area now fits the
  visible screen instead of hiding behind the browser's address bar.
- Comments on whiteboards: the new comment tool (C) pins a note to a spot on the board; everyone on
  the board can reply and mark it done, and new comments land in the others' inbox with a link
  that opens them.
- Quick capture in the command palette (Ctrl+K): type something like "Zahnarzt morgen 15 Uhr" and
  pick "Aufgabe anlegen" or "Termin anlegen"; date, time, !priority and #labels are read like in
  the tasks' quick add, and you stay on the page you were on.
- Cooking mode for recipes: "Kochmodus" shows the preparation one step at a time in large print,
  with the ingredients at hand, arrow keys to move on, and the screen kept on while cooking.
- New dashboard widget "Countdown": days until dates you add (concert, trip, deadline), plus your
  next vacation from the vacation planner.
- Saving note hotkeys works again: the server refused every save because it didn't know several
  editor actions (table of contents, comments, print, code block, sub- and superscript, …) and
  keys with a period or comma such as Ctrl+. for superscript.
- Shared whiteboards show who else is on the board: their avatars in the header ("… zeichnet
  gerade" while someone draws) and their pointer with their name on the board.
- Shared notes remember who wrote what: "Wer hat was geschrieben" in the note's header (or
  Ctrl+Alt+U) colors each person's text and lists the colors below the editor. Text written before
  a note was shared has no author.
- Shared whiteboards update live: what someone draws, erases, moves or retitles shows up for the
  others within about a second, and everybody always sees exactly the same board; Lunora checks
  that after every change and reloads the board if one ever differs. Drawing at the same time no
  longer ends in the "Jemand anderes hat das Whiteboard inzwischen geändert" question, and undo
  keeps working after the others' changes.
- Shared notes can be edited by several people at the same time: everyone's typing shows up for the
  others within about a second, including where they're writing and what they've selected, and
  nobody's text gets overwritten or ends in the "Konflikt" dialog any more. Undo only takes back
  your own changes. People with read access watch along live.
- A shared note can now be saved by editors even when it links to a note only its author can open.
- The wish list ("Wunschliste") takes links from other online shops too, not only Amazon: title,
  price, picture, rating and availability come from the product data most shops embed for search
  engines. Product pictures are now loaded through Lunora instead of straight from the shop, so the
  browser no longer contacts Amazon or the shop when a list is opened.
- New tool "Amazon-Wunschliste": paste Amazon product links (short links such as amzn.eu too) into
  named lists; Lunora reads title, price, picture, rating and availability from the product page and
  shows each list's total. Prices can be refreshed per item, and when Amazon blocks the lookup the
  item is kept so title and price can be entered by hand. Included in the data export.
- Whiteboards can be shared: in the overview, "Teilen" adds people by e-mail or username, who then
  draw and rename along (and get an inbox notification). Open editors of a shared board pick up the
  others' changes every few seconds, and if two people save at the same time, Lunora asks whether to
  keep your version or load theirs instead of silently overwriting. Members can leave a board.
- The global search finds text written on whiteboards (own and shared), with the matching passage
  shown under the result.
- Faster pages: the calendar no longer runs one query per event for its invitees, the system
  settings are read once per request instead of up to a dozen times, and the chat's live updates
  count unread notifications once instead of for every refreshed part.

## 2026-11-13

- Whiteboard: resize a selected element by its corners (or a line by its ends, Shift keeps the
  proportions), a highlighter, an optional dot grid that shapes snap to, "nach vorn"/"nach hinten",
  copy, cut and paste with Strg+C/X/V (also into another whiteboard), a thumbnail of each board in
  the overview, and PNG/SVG exports that carry the Inter font so text looks as it does on screen.
- Whiteboard: "Alles anzeigen" now zooms in on a small drawing instead of stopping at 100 %; filling
  is a bucket tool (click into a rectangle or ellipse, click again to clear it) and no longer a
  switch that got out of step with the selection; and the eraser can be set to remove whole strokes
  or only the part it touches.
- New tool: Whiteboards (`/tools/whiteboard/`) for free sketching with pen, eraser, lines, arrows,
  rectangles, ellipses and text in seven colors. Select, move, restyle, duplicate and delete what
  you drew, pan and zoom with mouse, keyboard or two fingers, undo/redo, autosave, and export as
  PNG, SVG or JSON (plus JSON import). Whiteboards show up in the global search, the command palette
  and the personal data export.
- Administration: the status panel shows the running version (commit) and which outside services
  are set up (e-mail delivery, Web Push, weather data, registration protection, error e-mails),
  without showing any keys.
- Administration: a "Testmail an mich senden" button checks the e-mail delivery, a new Konten panel
  counts accounts (total, active this week, unconfirmed e-mail, with 2FA) and links to the Django
  admin, and the audit log can be searched by account.

- The password forms in Settings → Sicherheit (change password, switch off 2FA, delete account)
  carry the account name for password managers, so they can update the right saved login.
- Administration: the status panel shows whether the database, the cache and the background
  automations (reminders, push, calendar syncs) are healthy, plus the time of the last automation
  pass; the "Werkzeuge" switch now names every tool it turns off.
- Fixed: the weather map showed OpenStreetMap's "Access blocked" tiles, because its tile requests
  carried no Referer; they now send the site's origin (never the page path).
- Settings → Profil: click the profile picture to change it (it saves right away); the separate
  image box is gone, and "Profilbild entfernen" sits under the e-mail address.
- Settings → Sicherheit can change the password (current password plus the new one twice); the
  device stays signed in, every other device is signed out. A link there starts the e-mail reset
  for a forgotten password.
- Calendar import and subscriptions understand series like "last workday of the month" (BYSETPOS)
  and "Monday of calendar week 2" (BYWEEKNO) instead of importing only their first date.
- Shopping list scans: compound items find products under a synonym of their last part, so
  "Speisemöhren" on the list is ticked off by scanning "Karotten".
- Fixed: several uploads sent at the same moment could together go past the storage limit; they
  are now checked one after another.
- Passkeys can be renamed: click a passkey's name under Settings → Sicherheit, type the new one and
  press Enter.

## 2026-11-12

- Sign in with a passkey alone: the login page has "Mit Passkey anmelden", which needs neither
  password nor code — the device asks for fingerprint, face or PIN instead. Works with the passkeys
  added under Settings → Sicherheit (two-factor sign-in stays required for them).
- Passkeys: with two-factor sign-in on, Settings → Sicherheit can add passkeys (fingerprint, face,
  device PIN or a security key). Signing in then offers "Mit Passkey bestätigen" instead of typing
  the code; the code and the recovery codes keep working.
- The sign-in e-mail now comes by default only for a new device or browser. Under Settings →
  Sicherheit → "E-Mail bei Anmeldung" it can be set to every sign-in or switched off.
- Fixed: shopping list items ticked off without a connection now stay ticked when the page is
  opened again while still offline, and are sent right away once it loads with a connection. The
  "im Wagen" count follows each tick at once, too.
- Fixed: on medium-wide windows the tasks toolbar ("Board", "Sortieren", the menu) was cut off and
  the task list could slide sideways after deleting a task. The toolbar now wraps.
- Fixed: the task counts next to "Eingang" and your lists update at once after adding, finishing
  or deleting a task.
- New accounts must confirm their e-mail address: registration sends a link, and signing in only
  works after it was opened (trying earlier sends the link again). Confirming sends a welcome mail;
  a completed password reset counts as confirmation too.
- Every successful sign-in sends an e-mail with time, device and IP address, so a login by
  someone else doesn't go unnoticed.
- The message after deleting something has a "Rückgängig" button that brings it straight back,
  without a detour through the trash.
- Habits (with their ticked days), vocabulary lists (with cards and learning progress) and recipes
  (with their places in the meal plan) now go to the trash too and can be restored for 30 days.
- The focus timer can book its focus blocks on a task: choose it under "Fokus-Zeit buchen auf",
  and the task's time tracking runs while you focus. Breaks don't count.
- The shopping list can be ticked off without a connection: the change shows at once and is sent
  as soon as the network is back.
- In a shared note, people who are typing right now are marked and named ("Mira bearbeitet
  gerade") next to the avatars of everyone who has the note open.
- Deleted tasks and events go to a trash first ("Papierkorb", linked from the tasks page and the
  calendar) and can be restored there for 30 days, with subtasks, comments, shares, tracked time,
  invitees and their answers. A restored task whose list or label was deleted meanwhile comes back
  without it.
- Recipes add their quantities up on the shopping list: 200 g Mehl from one recipe and 300 g from
  another become 500 g (g/kg and ml/l convert); quantities that don't fit together stay side by
  side ("1 Zehe + 2 Zehen"). A ticked-off item starts over with the new quantity.
- A recipe page converts to other servings ("Für 6 Portion(en)"), and the converted quantities go
  on the shopping list.
- Shared expenses have categories, and a group page shows each month's spending per category
  with your part of it. The CSV export has a category column.
- New dashboard widgets: "Heute gibt's" with today's (and tomorrow's) meals from the weekly plan,
  and "Geteilte Ausgaben" with your balance per group.
- The servings field in the weekly plan is labelled.
- Shared expenses can be split unevenly: by shares (e.g. 2 : 1) or by fixed amounts per person.
  Uneven splits show each person's amount in the list.
- Expenses can repeat every month (rent, subscriptions): Lunora adds them on their day, also
  for months it missed, until someone stops them under "Jeden Monat".
- A group's expenses download as a CSV file with one column per person.
- Each planned meal in the weekly plan has its number of servings; "Zutaten der Woche auf den
  Einkaufszettel" scales the quantities to the servings planned over the week.
- When someone enters your password correctly but then a wrong two-factor code, you get a warning
  in the inbox and by e-mail (at most one per 15 minutes), even with e-mail notifications switched
  off. It means someone knows your password.
- Turning two-factor login on signs out all your other devices, so sessions that only needed the
  password don't stay open.
- Fixed: the lock after five wrong two-factor codes could be outrun by sending many codes at
  once. Every attempt now counts before it is checked.
- New tool "Geteilte Ausgaben": a group for the flat, a holiday or a trip notes who paid what and
  splits it equally between the people chosen. Everyone sees their balance and the few payments
  that settle the group; "Bezahlt" records one once it has happened. Members add others by e-mail
  or username (they get an inbox notification and e-mail) and can leave once they are settled.
- Recipes have a weekly meal plan: put recipes on the days of the week and send all their
  ingredients to the shopping list in one click. An ingredient several recipes share lands on the
  list once.
- Recipes can be imported from a recipe website: paste the address and Lunora takes over title,
  portions, ingredients and steps, with a link back to the source. This works for the many sites
  that describe their recipes for search engines; the page is fetched by the Lunora server.
- "Freien Termin finden" in the event dialog suggests the next times on three different weekdays
  between 8 and 18 o'clock when you and everyone invited are free, for the length entered.
  Choosing one fills in date and time. Nobody sees anything about the others' appointments.
- The vacation planner no longer reloads the page when saving or deleting vacations and holidays,
  also from the calendar's right-click dialog.
- The number of unread notifications on the bell now updates right after an action, e.g. when an
  item is marked as read on the dashboard, instead of only on the next page load. Marking
  notifications as read, adding, editing and deleting vocabulary, removing vocabulary lists and
  editing recipes or putting them on the shopping list also no longer reload the page, and the
  vocabulary filter keeps its text while doing so.
- Ticking off, adding and deleting no longer reloads the whole page on the shopping list, tasks,
  calendar, habits and the dashboard's task, habit, notification, shopping and bookmark widgets:
  only the affected part updates, so scroll position, open details and the keyboard focus stay
  where they were. Moving events and tasks by drag and drop in the calendar works the same way.
  Other page changes fade over smoothly in browsers that support it.
- The dashboard has a "Einkaufszettel" widget: open items in store-aisle order with their emoji
  and quantity, ticked off right there, and a plus button to write down what's missing without
  leaving the dashboard. It sits next to the statistics in the default layout; dashboards set up
  before get it at the end and can move or hide it under "Dashboard anpassen".
- New tool "Rezepte": collect recipes with portions, ingredients (one per line, lines ending in ":"
  become sub-headings) and preparation. On a recipe, untick what's already at home and put the rest
  on your shopping list, or on a list shared with you, in one click. Quantities like "200 g" or
  "1 Pck." go into the item's quantity, and an ingredient already on the list comes back instead of
  being added twice.
- Scanning in the store now also ticks off items written under another name for the same product:
  "Möhren" for "Karotten", "Marmelade" for "Konfitüre", "Klopapier" for "Toilettenpapier".
- The notes sidebar and its search results now show every note. Accounts with more than 200 notes
  used to lose the rest from the list without any hint.
- Notes in folders no longer get cut off at the right edge of the sidebar when their title is long;
  the title ends with "…" instead.
- The shopping list can be shared: under "Gemeinsam nutzen" you name someone by e-mail or username,
  and from then on both of you add, tick off, scan and delete on the same list. A shared list
  refreshes itself every few seconds, so what one person ticks off in the store shows up for the
  other. Members switch between their own list and shared ones at the top of the page, can leave a
  list, and get an inbox notification (and e-mail) when a list is shared with them.
- The shopping list scans barcodes: "Scannen" opens the phone camera (browsers with barcode
  detection, e.g. Chrome on Android; elsewhere the number under the barcode is typed in). In the store
  a scan ticks off the matching item ("Milch" for "Frische Vollmilch"), at home it puts the product on
  the list. The first scan looks the product up on Open Food Facts and keeps it with brand, pack size,
  Nutri-Score and nutrition values, shown under the item; products Open Food Facts doesn't know are
  named once by hand. The lookup goes through the Lunora server, so Open Food Facts never sees who
  scanned what.
- "Neue Notiz" on a folder now also puts an imported Word document into that folder instead of the
  top level.
- Notes have fill-in fields: click into one and type, like in Word. Word documents bring theirs along
  (content controls and legacy form fields for text, dates and lists): Word's grey hint stays a grey
  hint until something is typed in, filled-in fields keep their value, and the Word export turns them
  back into Word input fields. New ones are inserted under "Einfügen" → "Eingabefeld" or with
  Ctrl+Alt+J. PDF, Markdown and the public link show an empty field as `__________`. Check boxes
  from Word become ☐/☒, and table rows inside repeating sections are no longer dropped.
- New tool "Einkaufszettel": a shopping list with optional quantities, tick items off in the store
  and clear the ticked ones in one go. Items get a matching emoji and are sorted by store aisle
  (fruit & veg, dairy, drinks, …), ticked ones move to "Im Wagen", the name field suggests over 1,500
  everyday products and brands with their emoji and aisle while typing, and adding something
  that's already on the list brings that row back instead of writing it twice.
- More protection against abuse: specially built Markdown files can no longer tie up the server,
  failed logins are also limited per client across all accounts, attempt counters can't be outrun
  with parallel requests, and a data export can be started once every two minutes. Markdown lines
  over 10,000 characters are imported without inline formatting, and files with very many long
  lines are refused. Malformed diagrams and two-factor codes now get a normal error message.
- Notes can be exported as Word documents (.docx), from the button next to PDF and Markdown or with
  Ctrl+Alt+W. Headings, text formatting, colors, lists, tables, links and pictures come along.
- While subscribed calendars are switched off for the site, their events no longer make someone
  show up as busy in the availability check of an invitation.
- Hardened the Word import and calendar subscriptions against crafted input: specially built .docx
  files can no longer tie up the server, a broken or malicious subscribed calendar no longer stops
  notifications for everyone, and calendar servers that answer extremely slowly are cut off after
  30 seconds. Such a calendar shows "Der Kalender konnte nicht gelesen werden." and keeps its
  previous events; an .ics file with impossible dates is reported instead of causing an error page.
  Descriptions of imported and subscribed calendar events are cut off after 10,000 characters.
- A failing background job no longer holds up the others: if, say, the reminder e-mails fail, Web
  Push and scheduled chat messages still go out. `/healthz/` keeps reporting the problem.
- The note page keeps its A4 width on smaller desktop windows too and scrolls sideways, like a sheet
  in Word, instead of getting narrower. Text wraps the same in every window, and imported tables no
  longer stick out of the page.
- Password reset mails are limited to three per address and ten per client within an hour, so
  nobody can flood someone's inbox with them. Further requests get the usual confirmation page, so
  the limit doesn't reveal whether an address has an account.
- Stricter protection against injected scripts: every page now sends a Content-Security-Policy, so
  the browser only runs Lunora's own scripts (plus Cloudflare Turnstile and the weather map's
  Leaflet) and refuses scripts smuggled in through content.
- The global search also finds tasks by their labels and comments.
- The administration page's "Speicher" panel lists the ten accounts using the most storage.
- Storage limit per user: files uploaded to notes and chats count towards a limit (1 GB by default)
  that administrators set under Administration → Speicher, where 0 means no limit. Uploads, Word
  imports with pictures, duplicated notes and forwarded attachments that would exceed it are
  rejected with a message; existing files stay. Einstellungen → Sicherheit shows how much you use.
- Word documents (.docx) can be imported as notes, from the "Neue Notiz" dialog on the notes page or
  the data import in settings. Headings, paragraphs and alignment, bold/italic/underline/strike,
  super-/subscript, text colors, highlights, font sizes and fonts (mapped to the editor's choices),
  nested bullet and numbered lists, tables (merged cells, cell colors, column widths) and links come
  along; embedded pictures become note images (GIF/BMP/TIFF are converted to PNG).
- The note editor's page is now plain white with black text instead of following the color theme,
  so text and highlight colors look as they do in Word. In dark mode it works like Word's: a dark
  grey page on which the document's colors flip their lightness (dark blue headings turn light
  blue, light cell shading dark), while pictures and code blocks stay as they are.
- Table cells in notes show their background color (e.g. from imported Word tables), and
  paragraphs, headings and cells can carry Word's shading, rules and colored accent bars.
- Word import is closer to the original: headings keep their style's color, size and shading, all
  text keeps Word's size at 100 % zoom (the note page is A4 like Word's, so tables keep their
  proportions), black and white text keep their color, colored callout boxes and formula boxes keep
  their background and left bar, table borders keep their color, and tiny empty spacing lines are
  dropped. Note tables use Word-like cell margins and left-aligned header cells.
- The note editor's header is more compact: on wide screens the note actions sit next to the title
  instead of on their own row, so more of the document is visible.
- Recurring tasks can repeat every n days, weeks, months or years ("alle 2 Wochen"), and weekly
  tasks on chosen weekdays ("Mo und Do"). The next due date now keeps its local time of day across
  daylight-saving changes.
- The calendar page's category legend is replaced by a "Kalender" panel listing your subscribed
  calendars; open one to change its name, color and icon (e.g. a cake for birthdays), refresh or
  remove it. Its events show that icon.
- The calendar page works better on phones: the toolbar is more compact ("Termin" and "Heute" side
  by side), the mouse hints are hidden, day dots show their event color, and the "Heute" list's edit
  and delete buttons no longer appear empty.
- Clicking a holiday or vacation on the calendar page opens the vacation planner with that day
  highlighted for three seconds.
- The calendar page no longer shows the month statistics panel (event count, free and active
  days, weekly bars) below the calendar, and the calendar and sidebar no longer stretch to each
  other's height, so there are no large empty areas anymore.
- "Nächste Termine" on the calendar page is easier to scan: each entry has a date tile (today's
  is highlighted), the title on one line and its time, category and location below, with the
  series, invitation and subscription icons kept on the right instead of wrapping.
- Subscribe to external calendars: under Einstellungen → Kalender, paste the secret iCal address
  of a private Google, Outlook or iCloud calendar (https or webcal), pick a name and color, and
  its events show up read-only in every calendar view and in "Nächste Termine" on the dashboard.
  Lunora refreshes them about every 30 minutes (or on "Jetzt aktualisieren"), with series and
  time zones, from half a year back to a bit over a year ahead. The address is never shown again,
  exported or logged, and subscribed events stay out of Lunora's own subscription link. The admin
  feature flag "Externe Kalender" switches it off.
- Time report by month: "Woche | Monat" on the Zeiterfassung page switches to a monthly view with
  one bar per calendar week and a CSV per month. Both views also sum the time per task list and per
  label (a task with several labels counts for each), and the Monday summary e-mail now lists last
  week's tracked time with the three biggest tasks.
- Time tracking for tasks: a play/stop button on every open task starts a timer (starting another
  one stops the first, finishing the task stops it too), a banner shows what's running, and each
  task shows the time you tracked on it. "Zeiterfassung" (`/tasks/time/`) shows the week per day
  and per task, lets you add forgotten time and delete entries, and downloads the week as CSV.
  Tracked time is private, also on shared or assigned tasks.
- Comments on events: every event with invitees has a detail page (linked from the agenda, the
  lists, invitations, invited events in the month view and the edit dialog) with when and where,
  everyone's answer, accepting/declining, and a comment thread. New comments notify the organizer
  and invitees who haven't declined, in the notification center, by e-mail and Web Push.
- Fixed: the message menu in a chat no longer closes by itself when a new message arrives while it
  is open, and keyboard focus stays on the focused message during live updates.
- Fixed: an event ending exactly at midnight no longer also shows on the next day in the month and
  year views.
- Edit chat messages: "Bearbeiten" in the menu of your own message (up to 24 hours after sending,
  not for forwarded messages or polls) puts the text back into the input field; Enter saves,
  Escape cancels. Edited messages say "bearbeitet", and changed @-mentions notify newly named
  people and withdraw the notification from those no longer named.
- Calendar agenda view: "Agenda" lists the next four weeks as a list of days with events, tasks,
  holidays and vacations, skipping empty days. Times show where multi-day events start and end,
  own events open the edit dialog, and tasks can be ticked off right there.
- Audit log on the administration page: logins and failed logins, logouts, registrations, password
  resets, 2FA changes, signed-out devices, calendar feed links, data exports, account deletions,
  changed switches and "Alle anderen ausloggen", with account, time and IP address, filterable and
  kept for 180 days. Failed logins for unknown accounts don't store what was typed.
- Polls in group chats: "+" → "Umfrage erstellen" asks a question with 2–10 answers (optionally
  several per person). Everyone taps an answer to vote or to take the vote back, sees the counts
  and who voted, and the creator can end the poll.
- Send chat messages later: "+" → "Später senden" picks a date and time (up to a year ahead, in your
  own timezone). Planned messages are listed above the input field only for you, where they can be
  sent right away or deleted; they go out on time through the background automations, or as soon
  as the chat is open.
- @-mentions in group chats: typing "@" suggests the members (and "@alle" for everyone). Mentioned
  people see their name highlighted, an "@" next to the chat's unread count, and get a notification
  in the notification center, by e-mail and Web Push even while they muted the chat. The new
  "Nachrichten" row in the notification settings turns these channels off.
- While a dialog is open (new event, task, forwarding, command palette, …) the page behind it no
  longer scrolls with the mouse wheel or touch; only the dialog itself scrolls.
- Forward chat messages: "Weiterleiten" in a message's menu sends it, including an image, file or
  voice message, to another of your conversations. It arrives as "Weitergeleitet" from you, without
  naming who wrote the original.
- Event reminders: an event can remind you "Zum Beginn", 5/15/30 minutes, 1–2 hours, 1–2 days or a
  week before it starts. The reminder reaches you and everyone who accepted the invitation, through
  the notification center, e-mail, Web Push and the browser, with the event's time, place and a link
  to its day. Moving or editing the event moves the reminder along; events with a reminder show a
  bell in the lists.
- Health check for monitoring: `/healthz/` answers 200 while the database, the cache and the
  background automations are working and 503 otherwise, with only a status word per check.
- Accessibility pass over all pages (checked with axe-core in light and dark mode, including open
  dialogs, and by keyboard): every form field now has a label for screen readers, labels no longer
  point at a field of another form on the same page, the notes editor, its checklist boxes and the
  dark-mode toggle have German labels, page regions are announced correctly, and the week view's
  event details have enough contrast. New keyboard alternatives: Alt+↑/↓ moves the focused task
  (manual sort) or list, Enter opens the actions of a focused chat message (Escape returns to it),
  and Enter/Space on a vacation-planner day opens its menu (Shift+Enter selects a range). Colour
  pickers and practice options show a visible focus ring.
- Faster note search on PostgreSQL: the searchable text of every note is now kept in an indexed
  column that is updated on save, instead of being re-analysed for every search. Results and their
  order stay the same.
- Tasks have a board view: "Board" next to "Liste" shows the tasks in the columns "Offen", "In Arbeit"
  and "Erledigt". Drag a card into another column, or use the three status buttons on each card. The
  new "In Arbeit" status also shows in the list and has its own filter.
- Share a task with several people ("Teilen mit" in a task's options): everyone it is shared with sees
  it with its subtasks under "Mit mir geteilt", can change its status and joins its comments, and is
  notified about the share and new comments. Only the owner edits or deletes it; anyone it was shared
  with can stop sharing it with themselves ("Teilen beenden").
- Fixed the task row buttons wrapping into a second line since "Als Vorlage speichern" was added.
- Calendar year view: "Jahr" in the view switch shows all twelve months at once, colours each day by
  how much is on it and marks holidays and vacations. A day opens its day view, a month name the
  month view.
- When inviting people to an event, the dialog shows next to each ticked person whether they are
  free, busy or on vacation at that time (only that status, no details of their events).
- An event's location links to a map search (OpenStreetMap) in the "Heute" and "Nächste Termine"
  lists, the invitations and the event dialogs; a web address as location opens the video call
  instead.
- Fixed labels in the calendar's dialogs pointing at the wrong field, because the create, edit and
  reminder forms used the same field ids.
- Notes with checklists show their progress (for example "2/5") in the note list; it turns green
  once every item is ticked and updates as soon as the note is saved.
- Voice messages in chats: the microphone button next to the text field records a message (up to
  five minutes, "Senden" or "Verwerfen"), which the chat plays back inline with its length. MP3,
  M4A, Ogg and WebM audio files can also be attached with the paperclip.
- Task comments can be edited (marked "bearbeitet") and deleted by their author.
- An assigned task can be declined or handed back ("Ablehnen oder zurückgeben", with an optional
  reason); the owner is notified and the task is theirs alone again.
- Task templates: save a task with its subtasks as a reusable checklist (copy icon in the row) and
  create new tasks from it in the "Vorlagen" sidebar section, optionally with a due date.
- Habit statistics: each habit shows a heatmap of the last year, the number of check-ins, its best
  streak and the completion rate of the last 30 days (12 weeks for weekly habits).
- Chat messages can be taken over as a task or an event from their context menu; the text lands in
  the quick-add field of the tasks page or the calendar, where a date can be added.
- Fixed the habit create form being squeezed into one row on phones.
- Tasks assigned to you now also appear in your calendar (with a small person icon). You can tick
  them off there; only the owner can drag them to another day.
- Habit reminders: give a habit a reminder time (when creating it, or with the bell on its card) and
  Lunora reminds you once in the notification center, by Web Push and by e-mail if it is still open
  then. Daily habits remind every day, weekly ones on Sunday if nothing was checked that week.
  Ticking the habit off removes the reminder again.
- Comments on assigned tasks: owner and assignee can write to each other below the task. The other
  side is notified in the notification center, by Web Push and by e-mail ("Aufgaben" category).
- Importing an .ics file keeps whole recurring series: "every second week", "Mondays and
  Wednesdays", "last Friday of the month" and similar rules now create all their dates instead of
  only the first one. Skipped dates (EXDATE) stay out, and single occurrences that were moved or
  cancelled in the source calendar are imported that way too.
- Assign tasks to other Lunora users: "Zuweisen an" in a task's options hands a top-level task
  to someone else. They get an inbox notice (plus e-mail and Web Push under the "Aufgaben"
  category), see the task and its subtasks under "Mir zugewiesen", can tick them off, and receive
  its due reminders instead of the owner. Editing and deleting stay with the owner.
- Search a chat's history: the search field in the chat header lists matching messages of that
  conversation, and a hit opens the history at that message, highlighted, with a link back to the
  newest messages.
- Drag your own calendar events with the mouse: onto another day in the month, week, three-day or day
  view (the time stays), or within the time grid to a new time. Drag the bottom edge of an event in
  the time grid to make it longer or shorter. A recurring event moves only that occurrence.
- The calendar has a day view and a three-day view next to the month and week, which suit phones
  better. The calendar remembers the view you picked last and opens it next time.
- Hiding a dashboard widget while customizing removes it from the grid right away instead of leaving
  it dimmed in place; "Sichtbare Widgets" brings it back. The arrows now skip hidden widgets, so
  every click visibly moves a widget.
- Fix the "Teilnehmer einladen" list in the calendar dialogs and the contact list for a new chat:
  each checkbox sits next to its name again instead of on a line of its own. The "Gruppenname" field
  of a new chat is styled like the other fields.
- Pages keep their scroll position when you page through them: switching calendar months or weeks,
  sorting or filtering no longer jumps back to the top. A link to a specific section still scrolls
  there.
- Recurring calendar events can be edited and deleted as "Nur dieser Termin", "Dieser und alle
  folgenden" or "Alle Termine der Serie". Following occurrences move along with the edited one and
  keep their time of day across daylight-saving changes; "Dieser und alle folgenden" splits them off
  into a series of their own. The edit dialog now has a delete button too.
- Drag a task in the calendar onto another day to move its due date (its time stays), or in the week
  view onto a time to set that time as well. A task moved or edited to a later due date reminds
  again at the new time.
- Quick add understands natural German: a new task like "Bericht abgeben Freitag 14 Uhr !hoch
  #arbeit" gets its due date, time, priority and an existing label from the title, and the calendar
  has a "Schnell eintragen" field that turns "Zahnarzt morgen 14 Uhr" into an event (all day when
  only a date is given). Dates like "morgen", "nächsten Montag", "in 2 Wochen", "15.3." and
  "5. Dezember" work.
- Notes can be shared through a public link: in the share dialog, the owner turns on a read-only
  address that anyone can open without signing in, can replace it with a new one, or turn it off.
  Formulas, images and attachments show up on the public page; administrators can disable public
  links in the administration.
- The calendar has a week view next to the month: a switch in the toolbar shows Monday to Sunday
  with a time grid, where overlapping events sit side by side and a line marks the current time.
  All-day and multi-day events, holidays, vacations and due tasks sit in a row above the grid.
  Right-click a time (tap it on a phone) or drag across a time span to create an event there.
- New "Weiß" color theme: a plain white page (neutral dark in dark mode) without tinted
  background waves.
- The weather map's popups, tooltips and zoom buttons, the dropdown lists in forms, and the paper of
  the notes editor now follow the color theme instead of staying sand-colored.
- Darstellung offers "System" next to the light and dark mode: the page then follows the device's
  setting and switches along when it changes. The browser toolbar on phones now takes the page's
  color instead of a fixed sand tone.
- New "Farbthema" setting under Darstellung (Sand, Terrakotta, Rosé, Lavendel, Ozean, Lagune, Wald,
  Schiefer) recolors the whole page (background, panels and text) in light and dark mode. The
  background waves are now drawn by the page itself and pick up the accent color too. A "Farbstärke"
  slider sets how strongly the theme tints the background and panels.
- The focus timer no longer sits directly against the page header; it gets the same spacing as the
  other tool pages.
- The bookmarks widget adds new links through a plus in its header that opens a small dialog, so
  the widget no longer carries the name and address fields itself.
- Vacations and public holidays from the vacation planner now appear in the calendar, in "Nächste
  Termine" on the calendar page and the dashboard, and in the calendar subscription (ICS feed).
- Create calendar events directly in the month grid: right-click a day (tap it on a phone), or drag
  across several days for an all-day event spanning them. Events can now have an end date ("Bis").
- The vacation calendar is larger and works directly: right-click a day (tap it on a phone) or drag
  across several days to add a vacation or a custom holiday, or to edit the vacations and holidays
  on those days, in a dialog without leaving the calendar.
- New "Gewohnheiten" tool: track daily or weekly habits, tick off today or the past week, and see
  your streak. A new dashboard widget ticks today's habits off without leaving the dashboard.
- New "Fokus-Timer" tool: focus intervals with short and long breaks, a sound and an optional
  browser notification at the end of each phase, and adjustable lengths that this browser
  remembers.
- New "Lesezeichen" dashboard widget for your own links to frequently used websites.
- Import data from other apps in the "Sicherheit" settings tab: Markdown files become notes (a
  Lunora export imports back as the same notes) and .ics calendar files become events; events that
  were already imported are skipped.
- The tools area is no longer described as school-only.
- Fix the vacation planner showing the suggested federal state (e.g. Nordrhein-Westfalen) instead
  of the saved one after saving a year; the saved state was stored but not displayed.
- The vacation calendar switches months without reloading the page or jumping to the top, and long
  holiday names no longer spill out of their labels.
- Round header and icon buttons keep a readable icon on hover in dark mode with every accent color.
- The "Kompaktheit" appearance setting is removed; all pages use the comfortable spacing.
- Dashboard widgets sit on a phone-style grid: "Klein" is a 2×2 tile, "Mittel" a wide 4×2 tile,
  "Groß" a 4×4 tile and "Volle Breite" a strip across the whole width. Widgets line up without
  holes, small ones pair up side by side on tablets, and phones keep one column. Widgets you had
  set to "Groß" become "Volle Breite" so they stay as wide as before.
- Fix deleting, restoring, moving and saving notes failing with "Der Server hat keine gültige
  Antwort gesendet" on the PostgreSQL production database. Browser notifications for note
  mentions/comments and calendar invitations could fail the same way and are fixed too.
- The Lunora logo on the dashboard and the sign-in pages follows your accent color (and a
  dashboard widget's own color) instead of always staying sand-colored.
- The calendar is no longer school-specific: event categories are now Termin, Meeting, Deadline,
  Privat and Sonstiges, and new events start as "Termin". Existing Klassenarbeiten, Tests and
  Referate become "Termin", Abgaben become "Deadline". Open tasks with a due date now also appear
  in the month view on their due day and can be ticked off there directly.
- Settings page polish: the section tabs size to their labels ("Benachrichtigungen" no longer
  overflows) and scroll sideways below 920 px, the selected theme and density options are clearly
  filled instead of only outlined, hovering an option no longer looks like selecting it, hover
  effects no longer stick after tapping on phones, the density options stack on narrow phones
  instead of breaking words, and the notification matrix fits a 375 px screen.
- Redesigned, more customizable dashboard: every widget can be small, medium, large or full width
  and get its own color, list widgets show 3, 5 or 8 entries, the weather widget can hide
  tomorrow, the statistics widget opens on week or month, and the quick-access widget shows only
  the tiles you pick. Three one-click presets ("Übersicht", "Fokus", "Kompakt") are a starting
  point. Widgets now share one header style and only take the height their content needs instead
  of stretching into empty space; tasks with their "erledigt" button moved out of the
  notifications widget into the tasks widget, and "Letzte Tools" became "Zuletzt genutzt", ordered
  by the sections you opened last in this browser. Also fixes a screen-reader status text that was
  visible in the weather widget.
- New logo: a simple gold "orbit" mark replaces the detailed moon illustration on the dashboard,
  login and password pages, offline page, favicon and app icons, and stays legible as a 16 px tab
  icon. Installed apps pick up the new icon after their next update.
- Command palette: press Ctrl+K (Cmd+K on Mac) on any page to jump to a page or settings section by
  typing, or to search everywhere for the typed text.
- See where you are signed in: the "Sicherheit" settings tab lists your devices with browser, system
  and last activity, and signs out single devices or all others at once.
- Delete your account yourself in the "Sicherheit" settings tab after confirming your password. All
  your data is removed, including attachments and your profile picture.
- Get notified when someone shares a vocabulary list with you: the share shows up in the
  notification inbox and, if enabled, by e-mail or Web Push. A new "Werkzeuge" row in the
  notification settings controls these channels separately from notes.
- Optional two-factor login: in the new "Sicherheit" settings tab, users can connect an authenticator
  app via QR code and get ten one-time recovery codes. After the password, the login then asks for a
  6-digit code; wrong codes are throttled per account, and the admin sign-in goes through the same
  check.
- Personal data export: the "Sicherheit" settings tab downloads everything you created in Lunora as a
  ZIP archive (notes as Markdown with attachments, tasks, events, sent messages, vocabulary lists, UML
  diagrams, vacation data and settings).
- Share vocabulary lists with other users by e-mail or username. Recipients find them under „Mit dir
  geteilt" and take over a copy that they practice with their own learning progress.
- The global search also finds vocabulary lists (by title or by the words they contain) and UML
  diagrams.
- Turn the calendar into a standalone school calendar: importing external iCal/Google calendars
  is removed (previously imported events are deleted), and events now carry a category
  (Klassenarbeit, Test, Referat, Abgabe, Sonstiges) that sets their color. Instead, each user can
  create a private subscription link in the settings and subscribe to their Lunora calendar from
  Google Calendar, Apple Calendar or Outlook; the link can be regenerated or disabled at any time.
  The admin feature flag "Kalendersynchronisierung" becomes "Kalender-Abo".
- Font sizes follow one shared type scale instead of about 40 slightly different values, so labels,
  captions and headings look the same size on every page.
- Unify the look across all pages: Calendar, Messages, Weather and Tasks no longer override the
  accent color with their own green/rose/blue/violet palette (Tasks also dropped its forced dark
  theme), so every page follows the accent chosen in the settings. Status colors, radii, focus
  rings, switches, checkboxes and dialog backdrops now come from shared tokens in `base.css`; dark
  mode derives a lighter accent so accent text stays readable. Also fixes the message search button
  being cut off, missing padding on search result panels, transparent note dialogs and unmuted
  text in the vacation planner.
- Improve legibility in light and dark mode: notices and tab bars that sat directly on the background
  image get a glass surface, buttons and badges on the accent color use dark text, and muted text,
  accent text and status colors were darkened (light) or lightened (dark) to reach readable contrast.
- Update the notes editor build to Vite 8 (Rolldown) and vitest 5, KaTeX to 0.19.1, reportlab to
  5.1 and ruff to 0.17.2, plus the latest compatible transitive Python dependencies (cryptography,
  aiohttp, certifi, tzdata, …) in `constraints.txt`.
- Deployments validate the new commit in a temporary directory (own venv, `pip install` with
  constraints, `check --deploy`) before the production checkout is touched, so a broken dependency
  or configuration no longer leaves half-deployed code on disk.
- Self-host KaTeX's stylesheet and fonts instead of loading them from jsDelivr: the notes page no
  longer contacts a third-party CDN, and formulas keep their styling offline.
- Update KaTeX (formula rendering in notes) to 0.19; patch updates for highlight.js, ESLint and
  Prettier. `npm audit` is clean again.
- Pin every transitive Python dependency at its tested version in `constraints.txt`. CI and
  `scripts/deploy.sh` install with `-c constraints.txt`, so production gets exactly the tested set;
  regenerate it with `pip freeze` after changing a `requirements*.txt`.
- Update the notes editor to Tiptap 3.32 (upstream fixes for list-type switching, pasting and
  tables) and stop registering the underline extension twice, which Tiptap warned about.
- Upgrade Django to 6.1 and Pillow to 13, plus patch updates for gunicorn, psycopg, holidays,
  pywebpush, reportlab and ruff — deployments need `pip install -r requirements.txt`.
- Add a "Werkzeuge" (tools) page for school helpers, gated by a new `tools` feature flag, starting
  with a full UML class diagram editor: classes, abstract classes, interfaces, enums and notes;
  association, directed association, aggregation, composition, inheritance, realization,
  dependency and note links with labels and multiplicities; drag-and-drop, pan/zoom, multi-select,
  undo/redo, autosave, and export as PNG, SVG, PlantUML, Java skeleton code, or JSON (plus JSON
  import).
- Add a vocabulary trainer to the tools page: vocabulary lists with per-list languages, single and
  bulk entry (paste lines separated by tab, `;` or `=`), CSV export, and practice as flashcards,
  typing (accepts alternative meanings, optional bracketed parts and small typos) or multiple
  choice in either direction. Progress follows a five-box Leitner system, wrong answers come back
  within the same round, and terms can be read aloud via the browser's speech synthesis.
- Reduce idle CPU/GPU load: the messages page and dashboard pause live polling while the tab is
  hidden (so background tabs no longer mark chat messages as read), unchanged chat regions are no
  longer re-rendered on every poll, and the dashboard logo glow animates via opacity instead of
  repainting drop-shadow filters every frame.
- Cut server load of chat live updates: idle polls from the messages page and the dashboard's
  unread badge now get a tiny "unchanged" reply instead of re-rendering every chat partial, and
  opening a chat only writes the read marker when a newer message actually exists.
- Show a small avatar stack in the note editor header for other users who currently have the same
  shared note open, updated via a lightweight polling heartbeat.
- Automatically pick up a shared note's latest content when another user saves changes, without
  requiring a manual reload; falls back to the existing conflict dialog instead of silently
  discarding an unsaved local draft.
- Automatically redirect a shared note's other viewers back to the notes overview if the owner
  moves it to the trash, deletes it permanently, or revokes their share, instead of leaving them
  stuck on a note they can no longer access.
- Extend the global search to also cover tasks and vacation periods, alongside notes, messages,
  and calendar events.
- Add a `Ctrl+K`/`Cmd+K` shortcut to jump straight to search from anywhere.
- Add a skip-to-content link and honor the operating system's reduced-motion preference
  site-wide.
- Offer every IANA timezone (not just a fixed shortlist of ten) in the region settings.

## 2026-09-03

- Add a "Statistik" dashboard widget summarizing weekly task/note activity, upcoming events, and
  remaining vacation days.
- Add a Woche/Monat period toggle to the dashboard "Statistik" widget.
- Allow toggling a table's header row/column from the note editor's table context menu.
- Reject saving an overlapping vacation period server-side, closing a gap where only the
  client-side preview warned about overlaps.
- Add `ruff` (Python) and ESLint/Prettier (JavaScript) linting and formatting, enforced in CI.
- Extend the service worker to cache visited pages in a separate `PAGES_CACHE`, so previously
  viewed pages (not just the offline shell) still open without a network connection; the cache
  is cleared on logout so it can't resurface for the next person on a shared device.
- Expand vacation planner test coverage: holiday overrides, year-boundary calculations, the
  stdlib fallback holiday generator (validated against the `holidays` package's own output),
  and multi-year/multi-subdivision imports.

## 2026-09-01

- Add drag-and-drop reordering for tasks and task lists.
- Allow editing existing tasks and surface due tasks on the calendar.
- Add reading time, version comparison, and a left-nav layout to the notes workspace.
- Add drag-to-resize and free positioning for note images.
- Add a slash menu, drag/paste uploads, and table tooling to the note editor.
- Keep the dashboard clock's date and moment label live-updating.

## 2026-08-28

- Add a persistent notification center and Web Push notifications.
- Add extended task management (projects/lists, priorities, labels, subtasks) and a dashboard
  notification widget.
- Sync the note editor toolbar to the cursor's actual formatting, including a heading's
  effective bold/size, not just its marks.
- Split the note editor toolbar into Text/Insert tabs and add a table-of-contents panel.
- Fix a square-cornered focus ring on the note editor page.

## 2026-08-27

- Add dashboard customization with a widget catalog and quick actions.
- Add task management and content-hash static asset versioning.
- Add per-user note colors and icons.

## 2026-08-26

- Add an installable PWA with an offline fallback page.
- Improve product area navigation and visual hierarchy; polish German copy and the contextual
  dashboard greeting.

## 2026-08-25

- Overhaul the notes editor: folders, templates, note-to-note links, math (KaTeX), print
  support, and layout fixes.
- Add ranked full-text note search (PostgreSQL `tsvector` / SQLite substring fallback); fix two
  notes-page filter bugs.
- Harden the production deployment: idempotent setup, Gunicorn socket hardening, and a
  production health check.

## 2026-08-24

- Add calendar event editing.
- Prepare secure Ubuntu deployment (Gunicorn + Nginx).

## 2026-08-21

- Add the vacation planner with German public-holiday support and refreshed branding.

## 2026-08-18

- Add PWA icons and manifest, recurring calendar events, and app-wide search.

## 2026-08-11

- Add group chats, message attachments/replies, note mentions/comments, and calendar invites.
- Fix messaging/notes bugs; add password reset and login throttling.

## 2026-08-10

- Add notification automation (calendar reminders, weekly summaries) and improve mobile
  settings.

## 2026-08-05

- Add a rich-text notes workspace with sharing and PDF export.
- Add admin feature controls (system-wide feature flags, administration page), manual calendar
  events, and email-or-username login.

## 2026-08-04

- Add multi-calendar support and update the weather UI.

## 2026-06-25 – 2026-07-06

- Initial prototype: base Django project, workspace UI shell, dark mode, login and settings
  views, first calendar/iCal integration, and a responsive layout pass.
