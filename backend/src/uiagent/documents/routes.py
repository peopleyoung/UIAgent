from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response, UploadFile
from starlette.datastructures import UploadFile as StarletteUploadFile

from ..a2ui.generator import generate
from ..a2ui.validator import DocumentInvalid, check_finite_numbers, validate_document
from .store import DocumentStore, StoreError

ALLOWED = {"schemeId", "name", "a2uiDocument", "bindingSpec", "expectedSchemeRevision", "generator", "templateVersion", "catalogVersion"}
ALLOWED_CATALOG_URLS = {
    "https://indusmind.local/a2ui/catalogs/vision/v1/catalog.json",
    "https://a2ui.org/catalogs/basic/v1/catalog.json",
}
SENSITIVE_KEYS = {
    "token",
    "accesstoken",
    "access_token",
    "refreshtoken",
    "refresh_token",
    "apikey",
    "api_key",
    "secret",
    "clientsecret",
    "client_secret",
    "authorization",
    "cookie",
    "credential",
    "credentials",
    "privatekey",
    "private_key",
    "password",
    "connectionid",
    "sourceclientid",
    "pathmapper",
    "roots",
    "base_url",
    "baseurl",
    "sessionid",
}
SENSITIVE_PREFIXES = ("/home/", "/mnt/", "/var/", "/tmp/", "/etc/", "/Users/", "file:", "http://", "https://")


def default_data_dir() -> Path:
    configured = os.environ.get("UIAGENT_DATA_DIR", "").strip()
    if configured:
        return Path(configured)
    return Path.home() / ".local" / "share" / "uiagent"


def store() -> DocumentStore:
    return DocumentStore(default_data_dir() / "documents.sqlite3")


def clean_payload(payload: dict[str, Any]) -> dict[str, Any]:
    check_finite_numbers(payload)
    if set(payload) - ALLOWED or not {"schemeId", "name", "a2uiDocument", "bindingSpec", "expectedSchemeRevision"} <= set(payload):
        raise DocumentInvalid("DOCUMENT_SCHEMA", "/", "unexpected or missing document fields")
    if not isinstance(payload["name"], str) or not 1 <= len(payload["name"]) <= 200:
        raise DocumentInvalid("DOCUMENT_NAME", "/name", "name must contain 1 to 200 characters")
    return payload


def normalize_legacy_roles(payload: dict[str, Any]) -> dict[str, Any]:
    """Map the retired designer binding role to the current operator role.

    Older document snapshots and exported templates can outlive the role
    vocabulary that produced them. Keep this migration narrowly scoped to the
    persisted BindingSpec fields that carry an authorization role.
    """
    binding_spec = payload.get("bindingSpec")
    if not isinstance(binding_spec, dict):
        return payload

    actions = binding_spec.get("actions")
    if isinstance(actions, list):
        for action in actions:
            if not isinstance(action, dict):
                continue
            scope = action.get("scope")
            if isinstance(scope, dict) and scope.get("role") == "designer":
                scope["role"] = "operator"

    parameter_bindings = binding_spec.get("paramBindings")
    if isinstance(parameter_bindings, list):
        for binding in parameter_bindings:
            if isinstance(binding, dict) and binding.get("role") == "designer":
                binding["role"] = "operator"
    return payload


def _operator_from(request: Request) -> str:
    value = request.headers.get("x-operator", "").strip()
    return value[:64] if value else "local"


def router(
    manifest_for: Callable[[str], dict[str, Any]],
    publish: Callable[[dict[str, Any]], Awaitable[None]],
    require_operator: Callable[[Request], Any] | None = None,
    on_document_saved: Callable[[str], None] | None = None,
) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")

    def enforce_operator(request: Request) -> None:
        if require_operator is not None:
            require_operator(request)

    def validated(payload: dict[str, Any]) -> dict[str, Any]:
        normalize_legacy_roles(payload)
        clean_payload(payload)
        manifest = manifest_for(payload["schemeId"])
        if payload["expectedSchemeRevision"] != manifest["schemeRevision"]:
            raise StoreError(409, "SCHEME_REVISION_CONFLICT")
        validate_document(payload["a2uiDocument"], payload["bindingSpec"], manifest)
        return payload

    async def saved(result: dict[str, Any]) -> dict[str, Any]:
        await publish({"type": "document.saved", "documentId": result["documentId"], "revision": result["revision"]})
        if on_document_saved is not None:
            on_document_saved(str(result["documentId"]))
        return result

    @routes.get("/documents")
    async def list_documents(schemeId: str, cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        manifest_for(schemeId)
        items, next_cursor = store().list_page(schemeId, cursor=cursor, limit=limit)
        return {"items": items, "nextCursor": next_cursor}

    @routes.post("/documents", status_code=201)
    async def create_document(payload: dict[str, Any], request: Request) -> dict[str, Any]:
        enforce_operator(request)
        return await saved(store().save(validated(payload), operator=_operator_from(request), summary="create"))

    @routes.get("/documents/{document_id}")
    async def get_document(document_id: str, revision: int | None = None) -> dict[str, Any]:
        return store().get(document_id, revision)

    @routes.put("/documents/{document_id}")
    async def put_document(document_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        enforce_operator(request)
        match = request.headers.get("if-match", "").strip('"')
        if not match.isdigit():
            raise StoreError(409, "IF_MATCH_REQUIRED")
        if payload.get("bindingSpec", {}).get("documentId") != document_id:
            raise StoreError(422, "DOCUMENT_ID_MISMATCH")
        return await saved(store().save(validated(payload), int(match), operator=_operator_from(request), summary="update"))

    @routes.get("/documents/{document_id}/versions")
    async def versions(document_id: str, cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        items, next_cursor = store().versions_page(document_id, cursor=cursor, limit=limit)
        return {"items": items, "nextCursor": next_cursor}

    @routes.post("/documents/{document_id}/rollback")
    async def rollback(document_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        enforce_operator(request)
        if set(payload) != {"targetRevision", "expectedRevision"} or any(type(v) is not int or v < 1 for v in payload.values()):
            raise StoreError(422, "ROLLBACK_SCHEMA")
        result = store().rollback(
            document_id,
            payload["targetRevision"],
            payload["expectedRevision"],
            validate_fn=lambda target: validated({k: v for k, v in target.items() if k in ALLOWED}),
            operator=_operator_from(request),
            summary=f"rollback to r{payload['targetRevision']}",
        )
        return await saved(result)

    @routes.post("/schemes/{scheme_id}/documents/default", status_code=201)
    async def default_document(scheme_id: str, request: Request) -> dict[str, Any]:
        enforce_operator(request)
        payload = generate(manifest_for(scheme_id))
        result, doc = store().save_or_update(payload, operator=_operator_from(request), summary="default")
        await saved(result)
        return {**result, "document": doc}

    @routes.post("/templates/import", status_code=201)
    async def import_template(request: Request) -> dict[str, Any]:
        enforce_operator(request)
        form = await request.form(max_files=1, max_fields=0)
        upload = form.get("file")
        if not isinstance(upload, (UploadFile, StarletteUploadFile)) or not (upload.filename or "").endswith(".imui.json"):
            raise StoreError(422, "TEMPLATE_FILE_REQUIRED")
        try:
            data = await upload.read(5 * 1024 * 1024 + 1)
        finally:
            await upload.close()
        if len(data) > 5 * 1024 * 1024:
            raise StoreError(413, "TEMPLATE_TOO_LARGE")
        try:
            template = json.loads(data, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if (
                set(template)
                != {
                    "schemaVersion",
                    "documentId",
                    "sourceSchemeId",
                    "sourceSchemaVersion",
                    "sourceSchemeSha256",
                    "catalogVersion",
                    "generator",
                    "createdAt",
                    "templateVersion",
                    "document",
                }
                or template["schemaVersion"] != "1.0"
            ):
                raise ValueError()
            payload = validated(template["document"])
            manifest = manifest_for(payload["schemeId"])
            if (
                template["sourceSchemeId"] != manifest["schemeId"]
                or template["sourceSchemeSha256"] != manifest["sourceSha256"]
                or template["documentId"] != payload["bindingSpec"]["documentId"]
            ):
                raise StoreError(422, "TEMPLATE_SOURCE_MISMATCH")
            UUID(payload["bindingSpec"]["documentId"])
        except (ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, (DocumentInvalid, StoreError)):
                raise
            raise StoreError(422, "TEMPLATE_INVALID") from exc
        result, doc = store().save_or_update(payload, operator=_operator_from(request), summary="import")
        await saved(result)
        return {"templateId": result["documentId"], **result, "document": doc}

    @routes.get("/templates/{template_id}/export")
    async def export_template(template_id: str) -> Response:
        try:
            canonical_id = str(UUID(template_id))
        except (ValueError, TypeError) as exc:
            raise StoreError(422, "INVALID_TEMPLATE_ID") from exc
        snapshot = store().get(canonical_id)
        payload = {k: v for k, v in snapshot.items() if k in ALLOWED}
        manifest = manifest_for(payload["schemeId"])
        sanitized_doc = sanitize(payload)
        normalize_legacy_roles(sanitized_doc)
        clean_payload(sanitized_doc)
        validate_document(sanitized_doc["a2uiDocument"], sanitized_doc["bindingSpec"], manifest)
        template = {
            "schemaVersion": "1.0",
            "documentId": canonical_id,
            "sourceSchemeId": sanitized_doc["schemeId"],
            "sourceSchemaVersion": manifest["sourceSchemaVersion"],
            "sourceSchemeSha256": manifest["sourceSha256"],
            "catalogVersion": "1.0",
            "generator": sanitized_doc.get("generator", "rules"),
            "createdAt": datetime.now(UTC).isoformat(),
            "templateVersion": "1.0",
            "document": sanitized_doc,
        }
        data = json.dumps(template, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        return Response(
            data,
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{canonical_id}.imui.json"',
                "X-Template-SHA256": hashlib.sha256(data).hexdigest(),
                "X-Request-ID": str(uuid4()),
            },
        )

    return routes


def sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items() if k.lower() not in SENSITIVE_KEYS}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        if value in ALLOWED_CATALOG_URLS:
            return value
        if value.startswith(SENSITIVE_PREFIXES):
            return ""
        if len(value) > 2 and value[1:3] in {":/", ":\\"}:
            return ""
    return value
