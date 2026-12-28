"""安全边界测试：路径穿越、软链接逃逸、上传文件名净化、表达式沙箱、导入体积上限与 SSRF 白名单。"""

from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import uiagent.api.routes_system as routes_system
from conftest import EXAMPLE_NAME, import_example, manifest_of
from uiagent.assets.browse import PathSecurityError, browse, list_roots, resolve_within_roots
from uiagent.assets.uploads import sanitize_filename
from uiagent.llm.gateway import LlmError, LlmGateway
from uiagent.operators.safe_expr import (
    MAX_EXPRESSION_LENGTH,
    ExpressionError,
    evaluate,
    rewrite_if_calls,
    substitute_ports,
)

API = "/api/v1"
QUIET = {"queue_trigger_debounce_ms": 600_000}


def code_of(excinfo: pytest.ExceptionInfo[ExpressionError]) -> str:
    return excinfo.value.code


# --------------------------------------------------------------------------- 路径安全


def test_resolve_within_roots_accepts_root_and_children(tmp_path: Path) -> None:
    root = tmp_path / "images"
    (root / "sub").mkdir(parents=True)
    roots = (str(root),)
    assert resolve_within_roots(str(root), roots) == root.resolve()
    assert resolve_within_roots(str(root / "sub"), roots) == (root / "sub").resolve()
    assert resolve_within_roots(str(root / "sub" / ".."), roots) == root.resolve()


def test_resolve_within_roots_rejects_outside_paths(tmp_path: Path) -> None:
    root = tmp_path / "images"
    root.mkdir()
    roots = (str(root),)
    for candidate in ("/etc/passwd", str(tmp_path / "other"), str(root.parent)):
        with pytest.raises(PathSecurityError):
            resolve_within_roots(candidate, roots)


def test_resolve_within_roots_rejects_empty_and_unconfigured(tmp_path: Path) -> None:
    with pytest.raises(PathSecurityError) as excinfo:
        resolve_within_roots("", (str(tmp_path),))
    assert "不能为空" in excinfo.value.message
    with pytest.raises(PathSecurityError) as excinfo:
        resolve_within_roots("/data", ())
    assert "没有配置任何可浏览的图片根目录" in excinfo.value.message


def test_resolve_within_roots_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "images"
    root.mkdir()
    outside = tmp_path / "secrets"
    outside.mkdir()
    (outside / "token.txt").write_text("secret", encoding="utf-8")
    link = root / "escape"
    os.symlink(outside, link)
    with pytest.raises(PathSecurityError):
        resolve_within_roots(str(link), (str(root),))


def test_browse_skips_symlinks_and_counts_images(tmp_path: Path) -> None:
    root = tmp_path / "images"
    (root / "sub").mkdir(parents=True)
    (root / "a.png").write_bytes(b"x")
    (root / "sub" / "b.jpg").write_bytes(b"x")
    (root / "note.txt").write_text("x", encoding="utf-8")
    os.symlink(tmp_path, root / "linked")

    body = browse(str(root), (str(root),))
    assert body["imageCount"] == 1
    assert [item["name"] for item in body["directories"]] == ["sub"]
    assert body["directories"][0]["imageCount"] == 1
    assert body["allowedRoots"] == [str(root.resolve())]


def test_browse_rejects_file_path(tmp_path: Path) -> None:
    root = tmp_path / "images"
    root.mkdir()
    target = root / "a.png"
    target.write_bytes(b"x")
    with pytest.raises(PathSecurityError):
        browse(str(target), (str(root),))


def test_list_roots_reports_missing_root(tmp_path: Path) -> None:
    roots = list_roots((str(tmp_path / "missing"),))
    assert roots[0]["exists"] is False
    assert roots[0]["imageCount"] == 0
    assert roots[0]["subdirCount"] == 0


def test_api_browse_rejects_traversal(make_client: Any, sample_dirs: dict[str, Path]) -> None:
    client: TestClient = make_client()
    traversal = str(sample_dirs["ok"] / ".." / "..")
    response = client.get(f"{API}/assets/browse", params={"path": traversal})
    assert response.status_code == 400
    assert response.json()["code"] == "PATH_FORBIDDEN"


# --------------------------------------------------------------------------- 上传文件名


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("photo.png", "photo.png"),
        ("../../etc/passwd", "passwd.png"),
        ("..", "image.png"),
        ("", "image.png"),
        ("a b.png", "a_b.png"),
        ("脚本.png", "脚本.png"),
        ("payload.exe", "payload.png"),
        ("C:\\temp\\x.jpg", "x.jpg"),
    ],
)
def test_sanitize_filename(raw: str, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_keeps_only_basename() -> None:
    name = sanitize_filename("/var/www/../../secret/../ok_001.png")
    assert name == "ok_001.png"
    assert "/" not in name and "\\" not in name


# --------------------------------------------------------------------------- 表达式沙箱


def test_safe_expr_module_never_calls_eval_exec_or_compile() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "uiagent" / "operators" / "safe_expr.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    called = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert not called & {"eval", "exec", "compile", "getattr", "__import__"}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add((node.module or "").split(".")[0])
    assert modules <= {"__future__", "ast", "collections", "re", "typing"}


def test_evaluate_supports_ports_and_recipe_if() -> None:
    assert evaluate("if(<a> > <b>, <a> - <b>, 0)", {"a": 5, "b": 3}) == 2
    assert evaluate("if(<a> > <b>, 1, 2)", {"a": 1, "b": 3}) == 2
    assert evaluate("<a> * 2 + 1", {"a": 4}) == 9
    assert evaluate("clamp(<a>, 0, 10)", {"a": 42}) == 10


def test_substitute_ports_and_if_rewrite() -> None:
    assert substitute_ports("<a> + <b>") == ("v_a + v_b", ["a", "b"])
    assert rewrite_if_calls("if(a, 'if(', b)") == "_if_fn(a, 'if(', b)"
    assert rewrite_if_calls('x = "if("') == 'x = "if("'


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("", "EXPRESSION_EMPTY"),
        ("1 +", "EXPRESSION_SYNTAX_ERROR"),
        ("a.b", "EXPRESSION_FORBIDDEN_NODE"),
        ("[1, 2][0]", "EXPRESSION_FORBIDDEN_NODE"),
        ("lambda: 1", "EXPRESSION_FORBIDDEN_NODE"),
        ("[i for i in [1, 2]]", "EXPRESSION_FORBIDDEN_NODE"),
        ("{k: 1 for k in [1]}", "EXPRESSION_FORBIDDEN_NODE"),
        ("import os", "EXPRESSION_SYNTAX_ERROR"),
        ("__import__('os')", "EXPRESSION_FORBIDDEN_NAME"),
        ("open('/etc/passwd')", "EXPRESSION_FORBIDDEN_CALL"),
        ("len([1], x=1)", "EXPRESSION_FORBIDDEN_CALL"),
        ("1 / 0", "EXPRESSION_DIV_BY_ZERO"),
        ("1 // 0", "EXPRESSION_DIV_BY_ZERO"),
        ("1 % 0", "EXPRESSION_DIV_BY_ZERO"),
        ("2 ** 100", "EXPRESSION_POW_TOO_LARGE"),
        ("unknown_name", "EXPRESSION_UNKNOWN_VAR"),
        ("1 + 'a'", "EXPRESSION_OP_FAILED"),
    ],
)
def test_evaluate_rejects_dangerous_expressions(expression: str, expected: str) -> None:
    with pytest.raises(ExpressionError) as excinfo:
        evaluate(expression, {"a": 1})
    assert code_of(excinfo) == expected


def test_evaluate_rejects_overlong_expression() -> None:
    with pytest.raises(ExpressionError) as excinfo:
        evaluate("1 + " * MAX_EXPRESSION_LENGTH, {})
    assert code_of(excinfo) == "EXPRESSION_TOO_LONG"


def test_evaluate_rejects_too_many_nodes() -> None:
    with pytest.raises(ExpressionError) as excinfo:
        evaluate("1" + " + 1" * 400, {})
    assert code_of(excinfo) == "EXPRESSION_TOO_COMPLEX"


def test_evaluate_rejects_invalid_port_name() -> None:
    assert substitute_ports("<1bad> + 1") == ("<1bad> + 1", [])
    with pytest.raises(ExpressionError) as excinfo:
        evaluate("<1bad> + 1", {})
    assert code_of(excinfo) == "EXPRESSION_SYNTAX_ERROR"


def test_evaluate_missing_port_defaults_to_zero() -> None:
    assert evaluate("<missing> + 1", {}) == 1


# --------------------------------------------------------------------------- 导入体积与 SSRF


def test_scheme_import_rejects_oversized_file(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes_system, "MAX_SCHEME_BYTES", 1024)
    payload = b"{" + b" " * 4096 + b"}"
    response = client.post(f"{API}/schemes/import", files={"file": ("big.improject", payload, "application/json")})
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
    assert "超过上限" in response.json()["message"]


def test_import_example_only_accepts_improject_suffix(client: TestClient) -> None:
    response = client.post(f"{API}/schemes/import-example", json={"name": f"{EXAMPLE_NAME}.txt"})
    assert response.status_code == 404


def test_gateway_blocks_metadata_and_loopback_hosts(tmp_path: Path, make_client: Any) -> None:
    from conftest import build_settings

    for host in ("169.254.169.254", "metadata.google.internal", "localhost"):
        settings = build_settings(
            tmp_path,
            llm_base_url=f"http://{host}/v1",
            llm_api_key="k",
            llm_model="m",
            llm_allowed_hosts=("gateway.local",),
        )
        with pytest.raises(LlmError) as excinfo:
            LlmGateway(settings).chat([{"role": "user", "content": "hi"}])
        assert excinfo.value.code == "LLM_HOST_NOT_ALLOWED"


def test_state_and_manifest_never_expose_gateway_key(make_client: Any) -> None:
    client: TestClient = make_client(
        llm_base_url="https://gateway.local/v1",
        llm_api_key="sk-should-never-appear",
        llm_model="m",
        llm_allowed_hosts=("gateway.local",),
        **QUIET,
    )
    import_example(client)
    manifest_of(client)
    for path in (f"{API}/health", f"{API}/state", f"{API}/manifest", f"{API}/ai/prompt"):
        assert "sk-should-never-appear" not in client.get(path).text
