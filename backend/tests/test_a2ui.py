"""官方 A2UI 集成测试：官方包契约、Catalog、提示词、官方解析与校验、协议消息与自定义严格校验。"""

from __future__ import annotations

import json
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest

from conftest import EXAMPLE_NAME, EXAMPLES_DIR
from uiagent.a2ui.board import (
    build_default_board,
    build_template_board,
    card_id,
    pack_layouts,
    validate_board_document,
)
from uiagent.a2ui.catalog import (
    A2uiError,
    catalog_id,
    components_from_messages,
    get_catalog,
    load_catalog_schema,
    parse_response_text,
    prompt_sections,
    validate_messages,
)
from uiagent.a2ui.protocol import (
    binding,
    board_document,
    board_messages,
    create_surface,
    delete_surface,
    update_components,
    update_data_model,
)
from uiagent.a2ui.validator import ACTION_WHITELIST, validate_board
from uiagent.operators.base import port_lookup
from uiagent.recipe.manifest import build_manifest
from uiagent.recipe.parser import parse_improject

COMPONENTS = (
    "BoardGrid",
    "VisionImage",
    "RegionTable",
    "KpiValue",
    "OkNgLamp",
    "TextValue",
    "JsonValue",
    "TrendChart",
    "ActionButton",
)


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    path: Path = EXAMPLES_DIR / EXAMPLE_NAME
    parsed = parse_improject(path.read_bytes(), source_name=EXAMPLE_NAME, port_lookup=port_lookup)
    return build_manifest(parsed)


def kpi(card_id: str = "kpi_total", **extra: Any) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": card_id,
        "component": "KpiValue",
        "label": "产品总数",
        "value": binding("/live/globals/ProductTotal"),
        "unit": "件",
        "tone": "neutral",
        "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
    }
    card.update(extra)
    return card


def board(*cards: dict[str, Any], root: Any = None) -> dict[str, Any]:
    root_component = (
        root
        if root is not None
        else {
            "id": "root",
            "component": "BoardGrid",
            "columns": 12,
            "rowHeight": 96,
            "children": [card["id"] for card in cards if isinstance(card, dict) and "id" in card],
        }
    )
    return {"components": [root_component, *cards]}


def codes(report: dict[str, Any]) -> set[str]:
    return {item["code"] for item in report["errors"]}


# --------------------------------------------------------------------------- 官方包


def test_official_packages_are_installed() -> None:
    assert version("a2ui-core").startswith("0.10")
    assert version("a2ui-agent-sdk").startswith("0.15")


def test_official_symbols_come_from_official_modules() -> None:
    assert get_catalog().__class__.__module__.startswith("a2ui.")
    assert parse_response_text.__module__.startswith("uiagent.")
    import a2ui.agent as agent
    import a2ui.core as core
    import a2ui.utils as utils

    assert hasattr(core, "Catalog")
    assert hasattr(agent, "DirectJsonParser")
    assert hasattr(agent, "DirectJsonFormat")
    assert hasattr(utils, "validate_payload")


def test_catalog_loads_through_official_api() -> None:
    schema = load_catalog_schema()
    assert set(schema["components"]) == set(COMPONENTS)
    assert schema["protocolVersion"] == "1.0"
    assert catalog_id() == "https://uiagent.local/catalogs/vision/v1"
    assert get_catalog() is get_catalog()


def test_prompt_sections_cover_every_component() -> None:
    sections = prompt_sections()
    assert len(sections["baseRules"]) > 1000
    for name in COMPONENTS:
        assert name in sections["catalogInstructions"]


# --------------------------------------------------------------------------- 官方解析


def sample_message() -> dict[str, Any]:
    return create_surface(
        "board",
        [
            {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": ["kpi_total"]},
            kpi(),
        ],
    )


def test_parse_response_text_extracts_wrapped_block() -> None:
    text = (
        "好的，下面是看板：\n<a2ui-json>\n"
        + json.dumps([sample_message()], ensure_ascii=False)
        + "\n</a2ui-json>\n完成。"
    )
    messages = parse_response_text(text)
    assert messages[0]["version"] == "1.0"
    assert "createSurface" in messages[0]
    components = components_from_messages(messages)
    assert [item["id"] for item in components] == ["root", "kpi_total"]


def test_parse_response_text_accepts_single_message_object() -> None:
    text = "<a2ui-json>\n" + json.dumps(sample_message(), ensure_ascii=False) + "\n</a2ui-json>"
    assert len(parse_response_text(text)) == 1


def test_parse_response_text_without_block_raises() -> None:
    with pytest.raises(A2uiError) as excinfo:
        parse_response_text("这里没有任何代码块")
    assert excinfo.value.code == "A2UI_PARSE_EMPTY"


def test_parse_response_text_with_broken_json_raises() -> None:
    with pytest.raises(A2uiError) as excinfo:
        parse_response_text("<a2ui-json>\n{不是 JSON}\n</a2ui-json>")
    assert excinfo.value.code == "A2UI_PARSE_FAILED"


def test_unknown_component_survives_parse_but_fails_validation() -> None:
    broken = create_surface("board", [{"id": "root", "component": "Hologram", "children": []}])
    messages = parse_response_text("<a2ui-json>\n" + json.dumps([broken], ensure_ascii=False) + "\n</a2ui-json>")
    components = components_from_messages(messages)
    assert components[0]["component"] == "Hologram"
    assert "COMPONENT_UNKNOWN" in codes(validate_board({"components": components}))
    with pytest.raises(A2uiError) as excinfo:
        validate_messages(messages)
    assert excinfo.value.code == "A2UI_VALIDATION_FAILED"


def test_components_from_messages_without_components_raises() -> None:
    messages = [update_data_model("board", {"a": 1})]
    with pytest.raises(A2uiError) as excinfo:
        components_from_messages(messages)
    assert excinfo.value.code == "A2UI_NO_COMPONENTS"


def test_official_validator_accepts_generated_messages() -> None:
    validate_messages([sample_message(), update_data_model("board", {"nodes": {}})])


def test_official_validator_rejects_unknown_component() -> None:
    broken = create_surface("board", [{"id": "root", "component": "Hologram", "children": []}])
    with pytest.raises(A2uiError) as excinfo:
        validate_messages([broken])
    assert excinfo.value.code == "A2UI_VALIDATION_FAILED"


# --------------------------------------------------------------------------- 协议消息


def test_protocol_messages_carry_version() -> None:
    surface = create_surface("board", [kpi()], data_model={"a": 1})
    assert surface["version"] == "1.0"
    assert surface["createSurface"]["surfaceId"] == "board"
    assert surface["createSurface"]["catalogId"] == catalog_id()
    assert surface["createSurface"]["dataModel"] == {"a": 1}

    assert update_components("board", [kpi()])["updateComponents"]["components"][0]["id"] == "kpi_total"
    assert update_data_model("board", 1, path="/live/x")["updateDataModel"]["path"] == "/live/x"
    assert delete_surface("board")["deleteSurface"] == {"surfaceId": "board"}


def test_board_document_and_messages() -> None:
    document = board_document([kpi()], title="标题", note="备注")
    assert document["formatVersion"] == 1
    assert document["protocolVersion"] == "1.0"
    assert document["surfaceId"] == "board"
    assert document["title"] == "标题"

    messages = board_messages(document, {"nodes": {}})
    assert [list(item) for item in messages] == [["version", "createSurface"], ["version", "updateDataModel"]]
    assert messages[1]["updateDataModel"]["value"] == {"nodes": {}}


def test_binding_shape() -> None:
    assert binding("/live/globals/ProductTotal") == {"@path": "/live/globals/ProductTotal"}


# --------------------------------------------------------------------------- 看板生成


def test_pack_layouts_fills_rows_without_overlap() -> None:
    layouts = pack_layouts([(4, 6), (4, 2), (4, 2), (6, 4), (12, 4)])
    assert [item["x"] for item in layouts] == [0, 4, 8, 0, 0]
    assert [item["y"] for item in layouts] == [0, 0, 0, 6, 10]
    assert all(item["x"] + item["w"] <= 12 for item in layouts)
    for index, first in enumerate(layouts):
        for second in layouts[index + 1 :]:
            overlap_x = first["x"] < second["x"] + second["w"] and second["x"] < first["x"] + first["w"]
            overlap_y = first["y"] < second["y"] + second["h"] and second["y"] < first["y"] + first["h"]
            assert not (overlap_x and overlap_y)


def test_card_id_normalizes_node_id() -> None:
    assert card_id("img", "bdf2f84b-15f0") == "img_bdf2f84b15f0"


def test_default_board_is_valid(manifest: dict[str, Any]) -> None:
    document = build_default_board(manifest)
    report = validate_board_document(document)
    assert report["ok"] is True, report["errors"]
    ids = [item["id"] for item in document["components"]]
    assert ids[0] == "root"
    assert any(item.startswith("img_") for item in ids)
    assert any(item.startswith("lamp_") for item in ids)
    assert any(item.startswith("regions_") for item in ids)
    assert any(item.startswith("kpi_") for item in ids)
    assert any(item.startswith("trend_") for item in ids)
    assert document["components"][0]["children"] == ids[1:]


def test_default_board_binds_only_live_paths(manifest: dict[str, Any]) -> None:
    document = build_default_board(manifest)
    paths: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if "@path" in value:
                paths.append(value["@path"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(document)
    assert paths
    assert all(path.startswith("/live/") for path in paths)


def test_default_board_image_cards_bind_verdict(manifest: dict[str, Any]) -> None:
    document = build_default_board(manifest)
    cards = [item for item in document["components"] if item.get("id") != "root"]
    images = [item for item in cards if item["component"] == "VisionImage"]
    lamp_paths = {item["value"]["@path"] for item in cards if item["component"] == "OkNgLamp"}
    assert images
    for card in images:
        assert card["status"]["@path"].endswith("/meta/status")
        assert card["verdict"]["@path"] in lamp_paths or card["verdict"]["@path"].endswith("/meta/okNg")
    report = validate_board_document(document, manifest)
    assert report["ok"] is True, report["errors"]


def test_template_board_is_valid() -> None:
    document = build_template_board()
    report = validate_board_document(document)
    assert report["ok"] is True, report["errors"]
    assert [item["id"] for item in document["components"]] == ["root", "kpi_total", "btn_run"]


# --------------------------------------------------------------------------- 自定义严格校验


def test_valid_board_passes() -> None:
    report = validate_board(board(kpi()))
    assert report["ok"] is True
    assert report["errors"] == []


def test_literal_bindable_value_is_warning_only() -> None:
    report = validate_board(board(kpi(value=12)))
    assert report["ok"] is True
    assert [item["code"] for item in report["warnings"]] == ["LITERAL_VALUE"]


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ({"components": []}, "COMPONENTS_EMPTY"),
        ({"components": "nope"}, "COMPONENTS_EMPTY"),
        (board("not-an-object"), "COMPONENT_INVALID"),
        (board(kpi(card_id="1bad")), "COMPONENT_ID_INVALID"),
        (board(kpi(card_id="dup"), kpi(card_id="dup")), "COMPONENT_ID_DUPLICATE"),
        (board(kpi(component="Hologram")), "COMPONENT_UNKNOWN"),
        (board(kpi(unknown_prop=1)), "PROP_UNKNOWN"),
        (
            board({"id": "kpi_total", "component": "KpiValue", "layout": {"x": 0, "y": 0, "w": 6, "h": 2}}),
            "PROP_REQUIRED",
        ),
        (board(kpi(value={"@path": "/secrets/token"})), "BINDING_PATH_INVALID"),
        (board(kpi(value={"@call": "sum", "args": []})), "FUNCTION_CALL_FORBIDDEN"),
        (
            board(
                {
                    "id": "btn",
                    "component": "ActionButton",
                    "label": "危险",
                    "action": {"event": {"name": "scheme.delete", "context": {}}},
                    "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
                }
            ),
            "ACTION_NOT_ALLOWED",
        ),
        ({"components": [kpi()]}, "ROOT_MISSING"),
        (
            board(root={"id": "root", "component": "KpiValue", "label": "x", "value": 1, "children": []}),
            "ROOT_TYPE_INVALID",
        ),
        (
            board(root={"id": "root", "component": "BoardGrid", "columns": 12, "children": "kpi_total"}),
            "ROOT_CHILDREN_INVALID",
        ),
        (
            board(root={"id": "root", "component": "BoardGrid", "columns": 12, "children": ["ghost"]}),
            "CHILD_MISSING",
        ),
        (
            board(
                kpi(),
                root={"id": "root", "component": "BoardGrid", "columns": 12, "children": []},
            ),
            "COMPONENT_UNREACHABLE",
        ),
        (
            board({"id": "kpi_total", "component": "KpiValue", "label": "x", "value": binding("/live/stats")}),
            "LAYOUT_MISSING",
        ),
        (
            board(kpi(layout={"x": "0", "y": 0, "w": 6, "h": 2})),
            "LAYOUT_FIELD_INVALID",
        ),
        (board(kpi(layout={"x": 11, "y": 0, "w": 4, "h": 2})), "LAYOUT_OUT_OF_RANGE"),
        (board(kpi(layout={"x": 0, "y": 0, "w": 6, "h": 40})), "LAYOUT_OUT_OF_RANGE"),
        (
            board(kpi(card_id="kpi_a"), kpi(card_id="kpi_b", layout={"x": 3, "y": 1, "w": 6, "h": 2})),
            "LAYOUT_OVERLAP",
        ),
    ],
)
def test_validator_rejects(document: dict[str, Any], expected: str) -> None:
    report = validate_board(document)
    assert report["ok"] is False
    assert expected in codes(report), report["errors"]


def test_action_whitelist_is_enforced() -> None:
    assert ACTION_WHITELIST == {"flow.run", "stats.reset", "param.reset"}
    for name in ACTION_WHITELIST:
        card = {
            "id": "btn",
            "component": "ActionButton",
            "label": "操作",
            "action": {"event": {"name": name, "context": {}}},
            "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
        }
        assert validate_board(board(card))["ok"] is True


def test_document_validation_adds_official_errors() -> None:
    report = validate_board_document({"components": []})
    assert report["ok"] is False
    assert {"COMPONENTS_EMPTY", "A2UI_VALIDATION_FAILED"} <= codes(report)
