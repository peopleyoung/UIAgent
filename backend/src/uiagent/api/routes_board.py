"""看板接口：草稿/发布/版本/撤销/回滚/模板/导入导出与 A2UI 消息装配。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from ..a2ui.board import build_default_board, build_template_board, validate_board_document
from ..a2ui.catalog import A2uiError
from ..a2ui.protocol import DEFAULT_SURFACE_ID, board_messages
from .deps import board_of, runtime_of

router = APIRouter(prefix="/api/v1/board", tags=["board"])


class DraftBody(BaseModel):
    board: dict[str, Any]
    recordHistory: bool = False


class PublishBody(BaseModel):
    note: str = ""


class RollbackBody(BaseModel):
    version: int = Field(ge=1)


class ImportBody(BaseModel):
    document: dict[str, Any]


class ComponentPatchBody(BaseModel):
    """局部改单卡：只合并请求里给出的字段。"""

    title: str | None = None
    label: str | None = None
    layout: dict[str, int] | None = None
    props: dict[str, Any] | None = None


def _scheme_id(request: Request) -> str:
    scheme_id = runtime_of(request).scheme_id
    if not scheme_id:
        raise KeyError("尚未导入方案")
    return scheme_id


def _origin(request: Request) -> str | None:
    """回声抑制用的来源标识：优先 ``X-Client-Id`` 头，其次 ``clientId`` 查询参数。"""
    header = request.headers.get("x-client-id")
    if header:
        return header
    value = request.query_params.get("clientId")
    return value or None


@router.get("")
def get_board(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    service = board_of(request)
    scheme_id = _scheme_id(request)
    service.ensure_default(scheme_id, runtime.manifest())
    return service.get(scheme_id)


@router.get("/draft")
def get_draft(request: Request) -> dict[str, Any]:
    service = board_of(request)
    scheme_id = _scheme_id(request)
    board = service.get(scheme_id)
    return {"draft": board["draft"], "revision": board["draftRevision"], "updatedAt": board["updatedAt"]}


@router.get("/published")
def get_published(request: Request) -> dict[str, Any]:
    """未发布时返回 200 且 ``published`` 为 null，前端据此走草稿或提示。"""
    service = board_of(request)
    scheme_id = _scheme_id(request)
    board = service.get(scheme_id)
    return {"published": board["published"], "version": board["publishedVersion"]}


@router.post("/default")
def regenerate_default(request: Request) -> dict[str, Any]:
    runtime = runtime_of(request)
    scheme_id = _scheme_id(request)
    document = build_default_board(runtime.manifest())
    return board_of(request).save_draft(scheme_id, document, record_history=True, origin=_origin(request))


@router.get("/template")
def export_template(request: Request) -> dict[str, Any]:
    """导出最小模板看板；纯读，绝不改动草稿。"""
    _scheme_id(request)
    return {"template": board_of(request).template()}


@router.post("/template")
def use_template(request: Request) -> dict[str, Any]:
    return board_of(request).save_draft(
        _scheme_id(request), build_template_board(), record_history=True, origin=_origin(request)
    )


@router.put("/draft")
def save_draft(request: Request, body: DraftBody) -> dict[str, Any]:
    return board_of(request).save_draft(
        _scheme_id(request), body.board, record_history=body.recordHistory, origin=_origin(request)
    )


@router.post("/validate")
def validate_only(request: Request, body: DraftBody) -> dict[str, Any]:
    runtime = runtime_of(request)
    _scheme_id(request)
    return validate_board_document(body.board, runtime.manifest())


@router.post("/publish")
def publish(request: Request, body: PublishBody) -> dict[str, Any]:
    return board_of(request).publish(_scheme_id(request), body.note, origin=_origin(request))


@router.post("/undo")
def undo(request: Request) -> dict[str, Any]:
    return board_of(request).undo(_scheme_id(request), origin=_origin(request))


@router.post("/rollback")
def rollback(request: Request, body: RollbackBody) -> dict[str, Any]:
    return board_of(request).rollback(_scheme_id(request), body.version, origin=_origin(request))


@router.get("/versions")
def versions(request: Request) -> dict[str, Any]:
    return {"versions": board_of(request).get(_scheme_id(request))["versions"]}


@router.patch("/components/{component_id}")
def patch_component(request: Request, component_id: str, body: ComponentPatchBody) -> dict[str, Any]:
    """确定性局部改单卡：合并后整份校验，校验不过既不写库也不压撤销栈。"""
    runtime = runtime_of(request)
    service = board_of(request)
    scheme_id = _scheme_id(request)
    board = service.get(scheme_id)
    document = board["draft"] or board["published"] or service.ensure_default(scheme_id, runtime.manifest())

    components = [dict(item) for item in document.get("components", [])]
    index = next((position for position, item in enumerate(components) if item.get("id") == component_id), None)
    if index is None:
        raise KeyError(f"看板组件不存在：{component_id}")

    card = dict(components[index])
    changes = body.model_dump(exclude_unset=True)
    for key in ("title", "label"):
        if key in changes:
            card[key] = changes[key]
    if changes.get("layout") is not None:
        layout = card.get("layout")
        card["layout"] = {**(layout if isinstance(layout, dict) else {}), **changes["layout"]}
    for key, value in (changes.get("props") or {}).items():
        if key in ("id", "component", "layout"):
            raise ValueError(f"props 不允许修改 {key}")
        card[key] = value
    components[index] = card

    next_board = {**document, "components": components}
    report = validate_board_document(next_board, runtime.manifest())
    if not report["ok"]:
        raise A2uiError(
            "A2UI_VALIDATION_FAILED",
            "看板校验未通过",
            {"errors": report["errors"], "warnings": report["warnings"]},
        )
    saved = service.save_draft(scheme_id, next_board, record_history=True, origin=_origin(request))
    return {"board": saved["board"], "validation": saved["validation"], "revision": saved["revision"]}


@router.get("/export")
def export(request: Request) -> dict[str, Any]:
    return board_of(request).export(_scheme_id(request))


@router.post("/import")
def import_board(request: Request, body: ImportBody) -> dict[str, Any]:
    return board_of(request).import_board(_scheme_id(request), body.document, origin=_origin(request))


@router.get("/messages")
def messages(
    request: Request,
    source: str = Query(default="auto", pattern="^(auto|draft|published)$"),
    surfaceId: str = Query(default=DEFAULT_SURFACE_ID, min_length=1),
) -> dict[str, Any]:
    """装配官方 A2UI 消息：``source`` 选择草稿或已发布快照，``surfaceId`` 区分编排/生产面。

    ``source=published`` 且从未发布过时返回 404 ``BOARD_NOT_PUBLISHED``，绝不静默回退到草稿。
    """
    runtime = runtime_of(request)
    service = board_of(request)
    scheme_id = _scheme_id(request)
    board = service.get(scheme_id)
    if source == "draft":
        document = board["draft"] or board["published"]
    elif source == "published":
        document = board["published"]
        if document is None:
            raise A2uiError("BOARD_NOT_PUBLISHED", "看板尚未发布", {"schemeId": scheme_id})
    else:
        document = board["published"] or board["draft"]
    if document is None:
        document = service.ensure_default(scheme_id, runtime.manifest())
    return {
        "messages": board_messages(document, runtime.state()["live"], surface_id=surfaceId),
        "epoch": runtime.scheme_epoch,
    }
