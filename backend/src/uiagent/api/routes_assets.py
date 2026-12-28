"""输入源资产接口：白名单目录浏览、上传图片集、节点输入源覆盖。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Query, Request, UploadFile
from pydantic import BaseModel, Field

from ..assets.browse import browse, list_roots
from ..assets.uploads import save_input_set
from .deps import runtime_of, settings_of

router = APIRouter(prefix="/api/v1", tags=["assets"])


class SourceBody(BaseModel):
    path: str = Field(min_length=1)


@router.get("/assets/roots")
def roots(request: Request) -> dict[str, Any]:
    settings = settings_of(request)
    return {"roots": list_roots(settings.image_allowed_roots)}


@router.get("/assets/browse")
def browse_directory(request: Request, path: str = Query(min_length=1)) -> dict[str, Any]:
    settings = settings_of(request)
    return browse(path, settings.image_allowed_roots)


@router.post("/assets/input-sets")
async def upload_input_set(request: Request, files: list[UploadFile] = File(...)) -> dict[str, Any]:
    settings = settings_of(request)
    items: list[tuple[str, bytes]] = []
    for upload in files:
        data = await upload.read()
        items.append((upload.filename or "image", data))
    report = save_input_set(
        items,
        settings.data_dir / "assets" / "input-sets",
        max_file_bytes=settings.max_upload_bytes,
        max_files=settings.max_upload_files,
    )
    if not report["ok"]:
        reasons = "；".join(f"{item['name']}: {item['reason']}" for item in report["rejected"][:10])
        raise ValueError(f"上传失败：{reasons}")
    return report


@router.put("/nodes/{node_id}/source")
def set_source(request: Request, node_id: str, body: SourceBody) -> dict[str, Any]:
    return runtime_of(request).set_source_override(node_id, body.path)


@router.delete("/nodes/{node_id}/source")
def clear_source(request: Request, node_id: str) -> dict[str, Any]:
    return runtime_of(request).clear_source_override(node_id)
