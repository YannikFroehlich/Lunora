"""Files on a contract (LUNORA-207): the signed contract, a confirmation, an invoice.

Stored like ticket attachments under PRIVATE_MEDIA_ROOT and served only to the contract's owner
(`contract_file`). ticket_files.py removes a stored file with its row and keeps it while the contract
is in the trash.
"""

from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction

from app.models import ContractFile
from app.services.note_files import validate_note_upload
from app.services.storage_quota import ensure_storage_available
from app.services.ticket_files import IMAGE_TYPES, _display_name

CONTRACT_FILE_MAX_COUNT = 10
# The type a file is served as comes from here, never from what the browser said.
CONTRACT_FILE_TYPES = {".pdf": "application/pdf", **IMAGE_TYPES}
CONTRACT_FILE_ACCEPT = ",".join(dict.fromkeys(CONTRACT_FILE_TYPES.values()))


@transaction.atomic
def add_contract_files(contract, uploads):
    """Attach the uploads to the contract. All or none: returns an error text or ""."""
    if not uploads:
        return "Bitte wähle eine Datei aus."
    if contract.files.count() + len(uploads) > CONTRACT_FILE_MAX_COUNT:
        return f"Ein Vertrag kann höchstens {CONTRACT_FILE_MAX_COUNT} Dateien haben."
    files = []
    for upload in uploads:
        name = _display_name(upload)
        extension = Path(name).suffix.lower()
        if extension not in CONTRACT_FILE_TYPES:
            return f"{name}: Erlaubt sind PDF, JPG, PNG und WebP."
        try:
            validate_note_upload(upload, kind="image" if extension in IMAGE_TYPES else "file")
        except ValidationError as error:
            return f"{name}: {error.messages[0]}"
        files.append(
            ContractFile(
                contract=contract,
                uploaded_by=contract.owner,
                original_name=name[:255],
                content_type=CONTRACT_FILE_TYPES[extension],
                size=upload.size,
            )
        )
    try:
        ensure_storage_available(contract.owner, sum(file.size for file in files))
    except ValidationError as error:
        return error.messages[0]
    for file, upload in zip(files, uploads, strict=True):
        file.file.save(_display_name(upload), upload)
    return ""
