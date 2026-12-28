# 算子开发指南

M1 的 14 个算子全部通过同一套插件契约注册，新增算子不需要改引擎、接口或前端契约。本文说明契约、规则与验收要求。

## 1. 契约一览

`uiagent/operators/base.py`：

| 类型 | 说明 |
| --- | --- |
| `ValueType` | 端口值类型：`image` / `gray_image` / `regions` / `number` / `integer` / `boolean` / `string` / `json`（`StrEnum`，序列化取 `.value`） |
| `PortSpec(id, label, value_type, description="")` | 端口声明，出现在 Manifest、`/operators`、参数面板与 LLM 上下文 |
| `ParamSpec(key, label, type, default=None, min=None, max=None, enum_values=(), description="", unit=None)` | 参数声明，`type` ∈ `string` / `integer` / `float` / `boolean` / `enum` |
| `OperatorContext` | `node_id`、`flow_id`、`scheme_id`、`run_id`、`node_display_name`、`services`、`recipe_params`（按 recipe type 转换后的扁平值）、`raw_params`（recipe 原始结构） |
| `OperatorResult(outputs, intermediates, warnings, ok_ng)` | 节点输出；`ok_ng=False` 判定为 NG，`None` 表示不参与判定 |
| `OperatorError(code, message, details)` | 节点级明确错误，**禁止**用假 OK 掩盖失败 |
| `register_operator(...)` | 装饰器注册；同一 `op_id` 不允许跨模块重复注册 |

## 2. 新增一个算子

```python
# src/uiagent/operators/example.py
from typing import Any

import numpy as np

from .base import OperatorContext, OperatorError, OperatorResult, ParamSpec, PortSpec, ValueType, register_operator


@register_operator(
    op_id="indusmind.example",
    contract_version=1,
    display_name="示例算子",
    description="把灰度图按阈值翻转。",
    params_schema=(
        ParamSpec("threshold", "阈值", "integer", default=128, min=0, max=255, description="0-255"),
    ),
    input_ports=(PortSpec("image", "输入图像", ValueType.GRAY_IMAGE, "单通道灰度图"),),
    output_ports=(PortSpec("image", "输出图像", ValueType.IMAGE, "翻转后的图像"),),
    intermediate_ports=(PortSpec("stats", "统计", ValueType.JSON, "翻转像素占比"),),
)
def example(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    image = inputs.get("image")
    if image is None:
        raise OperatorError("INPUT_MISSING", "缺少输入图像", {"port": "image"})
    if not isinstance(image, np.ndarray):
        raise OperatorError("INPUT_TYPE_INVALID", "image 必须是 ndarray", {"type": type(image).__name__})

    threshold = int(params["threshold"])
    flipped = np.where(image > threshold, 0, 255).astype(np.uint8)
    ratio = float((flipped == 255).mean())
    return OperatorResult(
        outputs={"image": flipped},
        intermediates={"stats": {"threshold": threshold, "ratio": ratio}},
        warnings=[],
        ok_ng=None,
    )
```

然后在 `src/uiagent/operators/__init__.py` 的导入列表里加上该模块（导入即注册）。算子会立刻出现在 `GET /api/v1/operators`、Manifest（`supported`、`registryContractVersion`）、参数面板 schema 与 LLM 上下文里。

## 3. 规则

- **只写声明过的端口**：`outputs` / `intermediates` 的键必须来自 `output_ports` / `intermediate_ports`；未声明的键会被忽略，声明了输出却没有任何输出时节点状态为 `empty`。
- **参数不要自己解析**：`params` 已经是 `build_effective_params` 合并后的生效值（在线覆盖 > 配方值 > schema 默认值，并按 `ParamSpec` 做了类型与 min/max/enum 校验）。`ctx.recipe_params` 只用于需要“配方原值”的场景。
- **在线覆盖校验**：`PUT /nodes/{id}/params` 走 `validate_overrides`，未声明的键与越界/类型不符的键都会让接口返回 HTTP 顶层 `code` 为 `PARAM_INVALID`，逐键原因在 `details.errors[]`（未声明键的 `code` 是 `PARAM_UNKNOWN`），全部通过才落库。
- **端口值类型**：图像用 `numpy.ndarray`（灰度 2D、彩色 3D）；区域用 `list[dict]`，每个元素至少含 `bbox` 与 `area`（`is_regions` 判定）；其余用 Python 原生标量或可 JSON 化结构。序列化由引擎完成：图像写入帧缓存并返回 `{kind, imageId, imageUrl, width, height, channels[, overlays]}`，区域返回 `{kind:"regions", count, truncated, items}`（受 `UIAGENT_MAX_REGIONS_PER_PORT` 截断）。
- **运行期服务只能通过 `ctx.services`**：`queues`（`push` / `take`）、`globals`（`get` / `set`）、`tcp`（`broadcast` / `last_received`）、`cursors`（`next_index`）、`sources`（`resolve`）。这些门面是线程安全的。
- **线程约束**：`execute` 在工作线程执行（`asyncio.to_thread`），不要在算子里创建事件循环、等待协程或读写全局可变状态；耗时操作直接同步执行即可。
- **错误要可诊断**：`OperatorError` 的 `code` 用大写下划线（如 `PARAM_INVALID`、`INPUT_MISSING`、`IMAGE_READ_FAILED`），`details` 给出可定位的上下文。未预期异常会被引擎包装为 `OPERATOR_EXCEPTION` 并记录日志。
- **表达式**：需要按配方表达式求值时用 `operators/safe_expr.evaluate(expression, variables)`，变量名用 `<端口名>` 或全局变量名；它只允许算术、比较、布尔、三元与白名单函数（`if`/`min`/`max`/`abs`/`round`/`int`/`float`/`str`/`bool`/`len`/`clamp`），其余一律抛 `ExpressionError`。
- **禁止**：在算子里调用 `eval` / `exec` / `compile`、读写允许根目录之外的路径、把密钥写进输出。

## 4. 验收要求

1. 在 `backend/tests/test_operators.py` 增加该算子的单元测试：正常路径、参数边界、缺失输入、类型错误。
2. 依赖视觉结果的断言必须说明样本来源：内置合成样本（`origin=synthetic`）或真实图像；**禁止**用假数据冒充真实产线结果。
3. 全量门禁必须绿：`pytest tests`、`ruff check src tests`、`ruff format --check src tests`、`mypy`。

## 5. 已注册算子（14）

| opId | 名称 | 契约 | 输入 → 输出 | 中间产物 |
| --- | --- | --- | --- | --- |
| `indusmind.image-load` | 图像加载 | v3 | — → `image` | `source_info` |
| `indusmind.to-gray` | 转灰度 | v1 | `image` → `image` | `channels` |
| `indusmind.binarization` | 二值化 | v2 | `image` → `image` | `threshold_8bit`、`mask` |
| `indusmind.connected-components` | 连通域分析 | v2 | `image` → `image`、`regions`、`region_count` | `stats` |
| `indusmind.select-shape` | 形状筛选 | v2 | `regions` → `selected_regions` | `selected_count`、`rejected_count` |
| `indusmind.region-display` | 区域显示 | v1 | `image`、`regions` → `image`、`region_count`、`regions` | `overlays` |
| `indusmind.condition-check` | 条件判定 | v3 | `integer1` → `ok_ng` | `detail`、`result_text` |
| `indusmind.logic-operation` | 逻辑运算 | v2 | `operand1..3` → `result` | `operands` |
| `indusmind.string-compare` | 字符串比较 | v1 | `input1` → `result` | `actual` |
| `indusmind.value-convert` | 数值转换 | v1 | `in_text`、`in_int`、`in_bool` → `out_int`、`out_string` | `source_value` |
| `indusmind.format-text` | 格式化文本 | v1 | `text1`、`integer1..3`、`float1` → `text` | `used_ports` |
| `indusmind.variable-calculation` | 变量计算 | v1 | `integer1`、`integer2` → `out_int`、`out_float` | `expression_value` |
| `indusmind.send-data` | 发送数据 | v4 | `SendData1` → — | `sent`、`result_text` |
| `indusmind.receive-data` | 接收数据 | v5 | — → `out0..out3` | `received` |

精确的端口类型与参数 schema 以 `GET /api/v1/operators` 或 Manifest 为准。
