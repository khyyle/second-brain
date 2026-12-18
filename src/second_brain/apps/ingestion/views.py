"""HTTP entry points for staging, inspecting, retrying, and removing imports."""

from django.http import HttpRequest
from ninja import Router, Status

from second_brain.apps.ingestion.schemas import (
    ImportFile,
    ImportRequest,
    ImportSubmission,
    RetryImport,
)
from second_brain.apps.ingestion.services import file_imports
from second_brain.apps.library.models import Source
from second_brain.django_config.schemas import ErrorResponse

router = Router(tags=["Ingestion"])


@router.post(
    "/imports",
    response={202: ImportSubmission, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def import_files(request: HttpRequest, payload: ImportRequest) -> Status[dict]:
    """Stage selected files and return their vault-owned paths and current states."""
    return Status(202, {"files": file_imports.import_files(payload.paths, payload.source_type)})


@router.post(
    "/imports/retry",
    response={202: ImportFile, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse},
)
def retry_import(request: HttpRequest, payload: RetryImport) -> Status[Source]:
    """Return a failed input to the file queue."""
    return Status(202, file_imports.retry_import(payload.file_path))


@router.delete(
    "/imports", response={204: None, 400: ErrorResponse, 404: ErrorResponse, 409: ErrorResponse}
)
def delete_import(request: HttpRequest, file_path: str) -> Status[None]:
    """Remove one vault-owned copy, leaving the original alone."""
    file_imports.delete_import(file_path)
    return Status(204, None)


@router.get("/imports", response=list[ImportFile])
def list_imports(request: HttpRequest) -> list[Source]:
    """List the file queue and recorded outcomes, newest first."""
    return file_imports.list_imports()
