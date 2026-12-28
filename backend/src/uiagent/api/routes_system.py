"""系统与方案管理接口：健康检查、算子目录、示例、方案导入导出与清单。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Query, Request, UploadFile
from pydantic import BaseModel, Field

from .. import __version__
from ..operators.base import list_operators
from .deps import runtime_of, settings_of

router = APIRouter(prefix="/api/v1", tags=["system"])

MAX_SCHEME_BYTES = 32 * 1024 * 1024


class ImportJsonBody(BaseModel):
    content: str
    sourceName: str = "imported.improject"


class ImportExampleBody(BaseModel):
    name: str = Field(min_length=1)


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    settings = settings_of(request)
    bind_error = runtime.tcp_bind_error or runtime.tcp.bind_error
    return {
        "status": "degraded" if bind_error else "ok",
        "version": __version__,
        "schemeLoaded": runtime.parsed is not None,
        "schemeId": runtime.scheme_id,
        "schemeName": runtime.scheme_name,
        "bindError": bind_error,
        "tcp": runtime.tcp.status(),
        "frames": runtime.frames.stats(),
        "llm": {
            "configured": bool(settings.llm_base_url and settings.llm_model and settings.llm_api_key),
            "model": settings.llm_model,
            "allowedHosts": list(settings.llm_allowed_hosts),
        },
    }


@router.get("/operators")
def operators() -> dict[str, Any]:
    return {"operators": [definition.to_dict() for definition in list_operators()], "count": len(list_operators())}


@router.get("/examples")
def examples(request: Request) -> dict[str, Any]:
    root = settings_of(request).examples_dir
    items: list[dict[str, Any]] = []
    if root.is_dir():
        for path in sorted(root.glob("*.improject")):
            items.append({"name": path.name, "sizeBytes": path.stat().st_size})
    return {"root": str(root), "examples": items}


@router.get("/schemes")
def schemes(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    return {"schemes": runtime.storage.list_schemes(), "activeId": runtime.scheme_id}


@router.get("/schemes/current")
def current_scheme(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    return {
        "schemeId": runtime.scheme_id,
        "name": runtime.scheme_name,
        "loaded": runtime.parsed is not None,
        "epoch": runtime.scheme_epoch,
        "flows": len(runtime.parsed.project.flows) if runtime.parsed else 0,
        "nodes": sum(len(flow.nodes) for flow in runtime.parsed.project.flows) if runtime.parsed else 0,
    }


@router.post("/schemes/import")
async def import_scheme_file(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    data = await file.read()
    if len(data) > MAX_SCHEME_BYTES:
        raise ValueError(f"配方文件大小 {len(data)} 超过上限 {MAX_SCHEME_BYTES}")
    return runtime_of(request).import_scheme(data, file.filename or "uploaded.improject")


@router.post("/schemes/import-json")
def import_scheme_json(request: Request, body: ImportJsonBody) -> dict[str, Any]:
    return runtime_of(request).import_scheme(body.content, body.sourceName)


@router.post("/schemes/import-example")
def import_scheme_example(request: Request, body: ImportExampleBody) -> dict[str, Any]:
    settings = settings_of(request)
    name = Path(body.name).name
    path = settings.examples_dir / name
    if not path.is_file() or path.suffix != ".improject":
        raise KeyError(f"示例不存在：{body.name}")
    return runtime_of(request).import_scheme(path.read_bytes(), name)


@router.get("/schemes/export")
def export_scheme(request: Request, original: bool = Query(default=False)) -> dict[str, Any]:
    return runtime_of(request).export_scheme(original=original)


@router.post("/schemes/restore")
def restore_scheme(request: Request) -> dict[str, Any]:
    return runtime_of(request).restore_scheme()


@router.get("/manifest")
def manifest(request: Request) -> dict[str, Any]:
    return runtime_of(request).manifest()
