"""The cards on /tools/. Each id is also the tool's URL segment (/tools/<id>/) and its admin switch
(feature flag "tool_<id>", see app.services.system_settings). An entry with url_name=None renders
as "Bald verfügbar".
"""

TOOLS = (
    {
        "id": "habits",
        "title": "Gewohnheiten",
        "description": "Tägliche und wöchentliche Gewohnheiten abhaken und deine Serien im Blick behalten.",
        "icon": "fa-seedling",
        "url_name": "habits",
    },
    {
        "id": "shopping",
        "title": "Einkaufszettel",
        "description": "Aufschreiben, was fehlt, und im Laden abhaken.",
        "icon": "fa-basket-shopping",
        "url_name": "shopping_list",
    },
    {
        "id": "recipes",
        "title": "Rezepte",
        "description": "Lieblingsrezepte sammeln und die Zutaten mit einem Klick auf den Einkaufszettel setzen.",
        "icon": "fa-utensils",
        "url_name": "recipes",
    },
    {
        "id": "wishlist",
        "title": "Wunschliste",
        "description": "Produktlinks aus Onlineshops sammeln, mit Preis, Bild und Bewertung auflisten und den Gesamtpreis sehen.",
        "icon": "fa-gift",
        "url_name": "wish_lists",
    },
    {
        "id": "bookmarks",
        "title": "Lesezeichen",
        "description": "Links sammeln, mit Tags ordnen und mit Titel und Beschreibung der Seite wiederfinden.",
        "icon": "fa-bookmark",
        "url_name": "bookmarks",
    },
    {
        "id": "contracts",
        "title": "Verträge & Abos",
        "description": "Laufende Kosten zusammenrechnen und rechtzeitig vor jeder Kündigungsfrist erinnert werden.",
        "icon": "fa-file-signature",
        "url_name": "contracts",
    },
    {
        "id": "contacts",
        "title": "Kontakte & Geburtstage",
        "description": "Adressbuch mit Geburtstagen im Kalender und einer Erinnerung rechtzeitig vor jedem Geburtstag.",
        "icon": "fa-address-book",
        "url_name": "contacts",
    },
    {
        "id": "loans",
        "title": "Verliehen & geliehen",
        "description": "Festhalten, wer was von dir hat und was du von wem hast – mit Erinnerung zum Rückgabedatum.",
        "icon": "fa-handshake",
        "url_name": "loans",
    },
    {
        "id": "expenses",
        "title": "Geteilte Ausgaben",
        "description": "Gemeinsame Ausgaben eintragen, sehen, wer wem was schuldet, und ausgleichen.",
        "icon": "fa-scale-balanced",
        "url_name": "expense_groups",
    },
    {
        "id": "focus",
        "title": "Fokus-Timer",
        "description": "Konzentriert arbeiten in festen Intervallen mit kurzen und langen Pausen.",
        "icon": "fa-hourglass-half",
        "url_name": "focus_timer",
    },
    {
        "id": "uml",
        "title": "UML-Klassendiagramm",
        "description": "Klassen, Interfaces, Enums und Beziehungen zeichnen, als Bild, PlantUML oder Java-Code exportieren.",
        "icon": "fa-diagram-project",
        "url_name": "uml_diagrams",
    },
    {
        "id": "whiteboard",
        "title": "Whiteboard",
        "description": "Frei skizzieren mit Stift, Formen, Pfeilen und Text, als Bild exportieren.",
        "icon": "fa-pen-ruler",
        "url_name": "whiteboards",
    },
    {
        "id": "retro",
        "title": "Retrospektive",
        "description": "Sammeln, gruppieren, abstimmen, besprechen – mit dem Team, Gäste ohne Konto per Link.",
        "icon": "fa-clock-rotate-left",
        "url_name": "retro_boards",
    },
    {
        "id": "poker",
        "title": "Planning Poker",
        "description": "Gemeinsam im Team Story Points schätzen – mit Kartendecks, Gast-Link und direkter Ticket-Übernahme.",
        "icon": "fa-layer-group",
        "url_name": "poker_sessions",
    },
    {
        "id": "vocabulary",
        "title": "Vokabeltrainer",
        "description": "Vokabellisten anlegen, per Karteikarte, Eintippen oder Multiple Choice abfragen – mit Lernkartei.",
        "icon": "fa-language",
        "url_name": "vocabulary_lists",
    },
)
