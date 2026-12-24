# Documentation area

`/docs/` ("Doku", LUNORA-179) is Lunora's Confluence: spaces with a tree of pages, linked with tickets and releases. Logic in `app/services/docs.py`, views in `app/views/docs_views.py`, gated by the `docs` flag, which counts as off whenever `notes` is off (`_feature_flag` in `system_settings.py`).

## A page is a note

`DocPage` only gives a `Note` a place: space, parent, position, the release it is the changelog of, and tickets (`DocPageTicket`). Title, text, versions, attachments, comments, shares, export, live editing and the trash are the note's own, so nothing of that exists twice. Consequences:

- **Who may read or write a page is decided by the note** (`get_page` goes through `get_accessible_note`). The tree, the ticket links and the space belong to the owner: `docs_action` looks everything up with `space__owner=request.user`. Someone a page is shared with sees that page, never the space's name or its other pages.
- Writing happens in the notes editor (`/notes/<id>/`), which gets a `doc_page` in its context: back link to the reading view, no notes list beside it. `active_page` stays `notes` there, because the editor's styles hang on it.
- While the flag is on, pages stay out of the notes list and the search area `notes`; they have their own search area `docs`. With the flag off they show up as ordinary notes, so no text gets out of reach.
- Deleting a space deletes only its `DocPage` rows: the texts stay as notes.
- Deleting a page trashes its note. `_tree` hangs its subpages under the nearest living page above; the stored `parent` stays, so restoring puts everything back. The space page lists its trash.

## Tree

At most `MAX_DEPTH` (6) levels. `location` values (`space-<id>`, `page-<id>`, `project-<id>` for a project whose space is created with the first page) come from `location_choices` and are resolved, permission check included, by `resolve_location`. `move_page` takes the whole subtree along, locks the user's spaces and refuses cycles; `shift_page` swaps with the neighbour. A user has at most one space per project; other members of the project keep their own.

## Tickets and releases

The ticket page has a "Doku" panel (`ticket_docs_context`, `docs/partials/ticket_panel.html`): "Doku schreiben" makes a page from the `tech` template in the project's space, opened by the ticket's description, and existing pages can be linked. It names only pages the viewer may read; a page lists only tickets its reader may see. A project's releases have a "Changelog" button: `release_changelog` turns the release notes of the done tickets into a page and links those tickets; asked again, it opens the existing page. The page is a copy that is edited by hand, later changes to the release don't touch it. `DocPageTicket` is in the ticket's trash snapshot.

## Reading view

`DocHtmlRenderer` extends the public links' `NoteHtmlRenderer` (the second trust boundary) through its hooks `block`, `note_link` and `leaf`: heading ids for the table of contents, note links and ticket keys as links, each only where the reader has access. `image` wraps pictures in a `data-lightbox-trigger` link, which opens the lightbox shared with the tickets (`partials/lightbox.html`, `lightbox.js`, LUNORA-184); the page loads it only when it holds a picture.

"Mit KI zusammenfassen" (`app/services/doc_summary.py`, LUNORA-188) puts a summary above the text. Reading rights are enough. It lives only in the cache, per person and under a hash of the text, so it never changes the page and disappears once the text does.

## Assistants and export

`docs_get`, `docs_create`, `docs_update`, `docs_move`, `docs_delete`/`docs_restore` and `docs_space_save`/`docs_space_delete` (area `docs`, default none) reach only the user's own documentation pages, never personal notes or pages shared with them; ticket titles and keys also need the `tasks` area. `docs_update` refuses to replace a text holding what Markdown can't express (`append` still works) and keeps the old text as a version. `docs_image_add` puts a picture into a page (at the end, or with `section` at the end of the text under that heading): with `data_base64`, or without it through a one-time upload address like `ticket_attachment_add` (`_upload_address`, `store_upload`, which checks permission and page again). It goes through `create_attachment`, so the note's format, size and storage limits apply, and the file is removed again when the page can't be saved. `doku.json` in the data export holds the tree; the texts are in the notes part.

Own page templates (LUNORA-192) are the note templates (`NoteTemplate`): "Als Vorlage speichern" on a page makes one (reading the page is enough), "Neue Seite" offers them as `own-<pk>` after the built-in `TEMPLATES`, and the start page lists them for renaming and deleting. Their placeholders are filled in by `create_note`.
