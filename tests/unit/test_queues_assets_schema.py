import asyncio
import hashlib
import json
import struct
import threading
import time
from pathlib import Path
from uuid import uuid4

import cv2
import jsonschema
import numpy as np
import pytest
from uiagent.assets.security import PathMapper
from uiagent.assets.uploads import decode_upload
from uiagent.engine.frames import FrameStore
from uiagent.engine.operators import registry
from uiagent.engine.operators._base import OperatorParameters
from uiagent.engine.operators.core import Region, RegionDisplayOperator, RegionSet
from uiagent.engine.queues import DataQueue, QueueCoordinator, QueueFullError
from uiagent.engine.service import EngineService
from uiagent.engine.variables import VariableStore
from uiagent.schemes import import_scheme
from uiagent.state import OperatorResult, RunContext
from uiagent.values import PortValue

PROJECT = Path(__file__).parents[2]
SAMPLE = PROJECT / "examples/02_定子_全局触发_TCP_算法示例版.improject"
OVERLAY_SCHEMA = PROJECT / "schemas/vision/overlay.schema.json"


def test_queue_capacity_and_fifo_aggregate_join() -> None:
    async def case() -> None:
        queues = {key: DataQueue(key, 256, 10) for key in ("a", "b", "c")}
        coordinator = QueueCoordinator(queues, ("a", "b", "c"))
        for index in range(256):
            await queues["a"].put(index)
        with pytest.raises(QueueFullError):
            await queues["a"].put(257)
        for queue in queues.values():
            queue.clear()
        assert await coordinator.add("a", "a0", "a") is False
        assert await coordinator.add("b", "b0", "b") is False
        assert await coordinator.add("c", "c0", "c") is True
        for index in range(10000):
            for key in queues:
                await coordinator.add(key, f"{key}{index + 1}", f"{key}{index}")
        assert coordinator.consumed_batches == 10001
    asyncio.run(case())


def test_failed_aggregate_retry_commits_fifo_batch_once_and_stale_effect_is_dropped() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        queue_map = {
            str(item["id"]): DataQueue(str(item["id"]), queue_uuid=str(item["id"]))
            for item in scheme.project["dataQueues"]
        }
        variable_store = VariableStore({"ProductTotal": 0, "ProductOK": 0})
        engine = EngineService(scheme, variable_store, queue_map, FrameStore())
        station_rows = {
            "dq-weld": "焊接面结果:true,缺陷区域个数:0\r\n",
            "dq-crown": "皇冠面结果:true,缺陷区域个数:0\r\n",
            "dq-outer": "外圆面结果:true,缺陷区域个数:0\r\n",
        }
        for queue_id, row in station_rows.items():
            await queue_map[queue_id].put(row, "batch-retry")
        batch = await engine.coordinator.reserve_ready()
        assert batch is not None and batch.batch_id == "batch-retry"
        await engine.coordinator.fail(batch)
        retried = await engine.retry_batch("batch-retry")
        assert retried["state"] == "Ok"
        assert engine.coordinator.consumed_batches == 1
        assert await variable_store.snapshot() == {"ProductTotal": 1, "ProductOK": 1}
        assert all(queue.depth() == 0 for queue in queue_map.values())
        old_epoch = engine.stats_epoch
        await engine.clear_stats()
        await engine._commit_effects(
            [{"kind": "global-variable", "global": "ProductTotal", "text": "99", "statsEpoch": old_epoch}],
            "late-run",
            "station-flow",
            "manual",
        )
        assert await variable_store.snapshot() == {"ProductTotal": 0, "ProductOK": 0}

    asyncio.run(case())


def test_queue_full_effect_returns_queue_full_run_error() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        engine = EngineService(scheme, VariableStore(), {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}, FrameStore())
        target = next(queue for queue in engine.queues.values() if queue.source_id == "dq-weld")
        for index in range(target.cache_rows):
            await target.put(f"full-{index}")
        result = await engine.trigger(str(scheme.flows[0]["id"]))
        assert result["state"] == "Error"
        assert result["errorCode"] == "QUEUE_FULL"
        assert engine.flows[str(scheme.flows[0]["id"])].state.value == "Error"

    asyncio.run(case())


def test_empty_queue_target_name_does_not_match_an_empty_destination() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        engine = EngineService(scheme, VariableStore(), {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}, FrameStore())
        await engine._commit_effects([{"kind": "data-queue", "queue": "", "destination": "", "text": "must-not-route"}], "run", "flow", "manual")
        assert all(queue.depth() == 0 for queue in engine.queues.values())

    asyncio.run(case())


def test_failed_mixed_run_batch_is_isolated_until_manual_retry_even_when_queues_are_full() -> None:
    async def case() -> None:
        queues = {key: DataQueue(key, cache_rows=3) for key in ("a", "b", "c")}
        coordinator = QueueCoordinator(queues, ("a", "b", "c"))
        for queue_id, run_id in zip(("a", "b", "c"), ("run-a", "run-b", "run-c"), strict=True):
            await queues[queue_id].put(f"row-{queue_id}", run_id)

        batch = await coordinator.reserve_ready()
        assert batch is not None
        assert len({row.batch_id for row in batch.rows}) == 3
        await coordinator.fail(batch)
        assert await coordinator.reserve_ready() is None
        assert coordinator.failed_batches == {batch.batch_id}
        retried = await coordinator.retry(batch.batch_id)
        assert retried is batch
        assert tuple(row.value for row in retried.rows) == ("row-a", "row-b", "row-c")
        assert batch.batch_id not in coordinator.failed_batches

        full_queues = {key: DataQueue(key, cache_rows=3) for key in ("a", "b", "c")}
        full_coordinator = QueueCoordinator(full_queues, ("a", "b", "c"))
        for queue_id, run_id in zip(("a", "b", "c"), ("run-a", "run-b", "run-c"), strict=True):
            await full_queues[queue_id].put(f"row-{queue_id}", run_id)
        full_batch = await full_coordinator.reserve_ready()
        assert full_batch is not None
        for queue_id, queue in full_queues.items():
            for index in range(queue.cache_rows):
                await queue.put(f"replacement-{queue_id}-{index}", f"replacement-{index}")
        await full_coordinator.fail(full_batch)
        assert all(queue.depth() == queue.cache_rows for queue in full_queues.values())
        assert full_coordinator.failed_batches == {full_batch.batch_id}

    asyncio.run(case())


def test_one_thousand_real_aggregate_runs_commit_stats_without_drift() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        source_queues = {
            str(item["id"]): DataQueue(str(item["id"]), int(item.get("cacheRows", 256)), int(item.get("imageRows", 10)))
            for item in scheme.project["dataQueues"]
        }
        variables = VariableStore({"ProductTotal": 0, "ProductOK": 0})
        engine = EngineService(scheme, variables, source_queues, FrameStore())
        queue_rows = {
            "dq-weld": "焊接面结果:true,缺陷区域个数:0\r\n",
            "dq-crown": "皇冠面结果:true,缺陷区域个数:0\r\n",
            "dq-outer": "外圆面结果:true,缺陷区域个数:0\r\n",
        }
        aggregate_id = next(flow_id for queue in scheme.project["dataQueues"] for flow_id in queue["triggerFlowIds"])
        for index in range(1000):
            batch_id = f"aggregate-{index}"
            for queue_uuid in engine.coordinator.required:
                source_id = engine.queue_source_ids[queue_uuid]
                await engine.queues[queue_uuid].put(queue_rows[source_id], batch_id, stats_epoch=engine.stats_epoch)
            batch = await engine.coordinator.reserve_ready()
            assert batch is not None and batch.batch_id == batch_id
            values = {
                queue_id: row.value
                for queue_id, row in zip(batch.queue_ids, batch.rows, strict=True)
            }
            for queue_id, row in zip(batch.queue_ids, batch.rows, strict=True):
                source_id = engine.queue_source_ids[queue_id]
                item = next(item for item in scheme.project["dataQueues"] if item["id"] == source_id)
                values[str(item["name"])] = row.value
            result = await engine.trigger(
                str(aggregate_id),
                trigger_origin="aggregate",
                payload={"queue_rows": values, "variables": await variables.snapshot(), "batch_id": batch_id},
                cycle_id=batch_id,
                aggregate_batch=batch,
            )
            assert result["state"] == "Ok"

        assert engine.coordinator.consumed_batches == 1000
        assert await variables.snapshot() == {"ProductTotal": 1000, "ProductOK": 1000}
        assert all(queue.depth() == 0 for queue in engine.queues.values())

    asyncio.run(case())


def test_engine_enforces_per_flow_and_global_pending_limits() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        extra_flow_id = str(uuid4())
        scheme.flows.append({"id": extra_flow_id, "name": "extra-capacity-check", "nodes": []})
        queue_map = {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}
        engine = EngineService(scheme, VariableStore(), queue_map, FrameStore())
        release = asyncio.Event()
        entered = asyncio.Event()

        async def blocked(*args: object, **kwargs: object) -> dict[str, str]:
            entered.set()
            await release.wait()
            return {"state": "Ok"}

        engine._run_nodes = blocked
        first_flow = str(scheme.flows[0]["id"])
        per_flow_tasks = [asyncio.create_task(engine.trigger(first_flow)) for _ in range(32)]
        await entered.wait()
        assert engine.flows[first_flow].pending == 32
        with pytest.raises(RuntimeError, match="BUSY"):
            await engine.trigger(first_flow)
        release.set()
        await asyncio.gather(*per_flow_tasks)

        release.clear()
        work_flows = [str(flow["id"]) for flow in scheme.flows[:4]]
        global_tasks = [asyncio.create_task(engine.trigger(flow_id)) for flow_id in work_flows for _ in range(32)]
        while engine._run_count < 128:
            await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="BUSY"):
            await engine.trigger(extra_flow_id)
        release.set()
        await asyncio.gather(*global_tasks)

    asyncio.run(case())


def test_engine_reports_node_and_flow_timeout_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.engine.service as service_module

    scheme = import_scheme(SAMPLE)
    queue_map = {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}
    engine = EngineService(scheme, VariableStore(), queue_map, FrameStore())

    class SlowOperator:
        def execute(self, *args: object) -> OperatorResult:
            time.sleep(0.03)
            return OperatorResult.ok()

    monkeypatch.setattr(service_module, "NODE_TIMEOUT_SECONDS", 0.005)
    monkeypatch.setattr(service_module, "FLOW_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(service_module.registry, "get", lambda *args: SlowOperator())

    async def node_timeout() -> dict[str, object]:
        try:
            return await engine.trigger(str(scheme.flows[0]["id"]))
        finally:
            engine.executor.shutdown(wait=True)

    result = asyncio.run(node_timeout())
    assert result["state"] == "Error" and result["errorCode"] == "NODE_TIMEOUT"
    assert engine.flows[str(scheme.flows[0]["id"])].epoch == 1

    flow_engine = EngineService(scheme, VariableStore(), queue_map, FrameStore())
    monkeypatch.setattr(service_module, "FLOW_TIMEOUT_SECONDS", 0.005)

    async def slow_flow(*args: object) -> dict[str, str]:
        await asyncio.sleep(0.03)
        return {"state": "Ok"}

    flow_engine._run_nodes = slow_flow
    flow_result = asyncio.run(flow_engine.trigger(str(scheme.flows[0]["id"])))
    assert flow_result["state"] == "Error" and flow_result["errorCode"] == "FLOW_TIMEOUT"


def test_empty_queue_timeout_leaves_no_asyncio_tasks() -> None:
    async def case() -> None:
        queue = DataQueue("empty")
        current = asyncio.current_task()
        baseline = {task for task in asyncio.all_tasks() if task is not current}
        for _ in range(8):
            with pytest.raises(TimeoutError):
                await queue.get(timeout=0.001)
        await asyncio.sleep(0)
        remaining = {task for task in asyncio.all_tasks() if task is not current}
        assert remaining == baseline

    asyncio.run(case())


def test_three_station_mixed_origin_replies_target_clients_then_broadcast_summary() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        queues = {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}
        calls: list[tuple[str, str, str]] = []

        class FakeTcp:
            async def send_to(self, client_id: str, text: str) -> bool:
                calls.append(("target", client_id, text))
                return True

            async def broadcast(self, text: str) -> int:
                calls.append(("broadcast", "all", text))
                return 3

        engine = EngineService(scheme, VariableStore(), queues, FrameStore(), tcp=FakeTcp())
        effects = [
            {"kind": "communication-device", "text": f"station-{index}", "sourceClientId": f"client-{index}"}
            for index in range(3)
        ]
        effects.append({"kind": "communication-device", "text": "summary"})
        await engine._commit_effects(effects, "run-mixed", "aggregate", "aggregate")

        assert calls == [
            ("target", "client-0", "station-0"),
            ("target", "client-1", "station-1"),
            ("target", "client-2", "station-2"),
            ("broadcast", "all", "summary"),
        ]

    asyncio.run(case())


def test_frame_store_enforces_total_bytes_and_preserves_retained_frames() -> None:
    store = FrameStore(image_rows=0)
    store.MAX_FRAME_BYTES = 16
    store.MAX_TOTAL_BYTES = 16
    first = store.add(np.zeros((4, 4), np.uint8))
    store.retain(first.frame_id)
    with pytest.raises(ValueError, match="capacity"):
        store.add(np.ones((1, 1), np.uint8))
    assert store.get(first.frame_id) is first
    with pytest.raises(ValueError, match="16 MiB"):
        store.add(np.zeros((5, 5), np.uint8))


def test_failed_tcp_effect_is_exposed_for_manual_retry_without_stats_replay() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        queue_map = {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}
        variables = VariableStore({"ProductTotal": 7, "ProductOK": 5})
        published: list[dict[str, object]] = []

        async def publish(event: dict[str, object]) -> None:
            published.append(event)

        class FakeTcp:
            delivered = False

            async def send_to(self, client_id: str, text: str) -> bool:
                return self.delivered

            async def broadcast(self, text: str) -> int:
                return int(self.delivered)

        tcp = FakeTcp()
        engine = EngineService(scheme, variables, queue_map, FrameStore(), publish, tcp)
        await engine._commit_effects(
            [{"kind": "communication-device", "text": "ACK", "sourceClientId": "client-1", "statsEpoch": 0}],
            "run-1",
            str(scheme.flows[0]["id"]),
            "tcp",
        )
        retry_event = next(event for event in published if event.get("type") == "communication.retry")
        retry_id = str(retry_event["retryId"])
        assert retry_event["errorCode"] == "ConnectionError"
        assert retry_id in engine._communication_retry

        tcp.delivered = True
        result = await engine.retry_communication(retry_id)
        assert result == {"retryId": retry_id, "state": "resent"}
        assert retry_id not in engine._communication_retry
        assert await variables.snapshot() == {"ProductTotal": 7, "ProductOK": 5}

    asyncio.run(case())


def test_engine_single_step_retains_frames_and_resume_runs_remaining_nodes() -> None:
    async def case() -> None:
        scheme = import_scheme(SAMPLE)
        queue_map = {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}
        engine = EngineService(scheme, VariableStore(), queue_map, FrameStore())
        flow_id = str(scheme.flows[0]["id"])
        first = await engine.step(flow_id)
        assert first["state"] == "SingleStep" and first["cursor"] == 1
        second = await engine.step(flow_id)
        assert second["state"] == "SingleStep" and second["cursor"] == 2
        assert engine.flows[flow_id].step_retained_frame_ids
        resumed = await engine.resume(flow_id)
        assert resumed["state"] == "Idle" and resumed["cursor"] == 0
        assert not engine.flows[flow_id].step_retained_frame_ids
        assert not engine.frame_store._refs

    asyncio.run(case())


def test_run_context_uses_stats_epoch_snapshot_for_every_node(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.engine.service as service_module

    scheme = import_scheme(SAMPLE)
    engine = EngineService(scheme, VariableStore(), {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}, FrameStore())
    first_node_entered = threading.Event()
    seen_epochs: list[int] = []

    class RecordingOperator:
        def execute(self, inputs: object, parameters: object, context: RunContext) -> OperatorResult:
            seen_epochs.append(context.stats_epoch)
            first_node_entered.set()
            time.sleep(0.003)
            return OperatorResult.ok()

    monkeypatch.setattr(service_module.registry, "get", lambda *args: RecordingOperator())

    async def case() -> dict[str, object]:
        run = asyncio.create_task(engine.trigger(str(scheme.flows[0]["id"])))
        assert await asyncio.to_thread(first_node_entered.wait, 2.0)
        await engine.clear_stats()
        return await run

    result = asyncio.run(case())
    assert result["state"] == "Ok"
    assert seen_epochs and set(seen_epochs) == {0}


def test_preview_does_not_wait_for_or_mutate_production_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    scheme = import_scheme(SAMPLE)
    engine = EngineService(scheme, VariableStore(), {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}, FrameStore())
    entered = asyncio.Event()
    release = asyncio.Event()

    async def controlled_run(*args: object) -> dict[str, str]:
        preview = bool(args[8])
        if preview:
            return {"state": "Ok"}
        entered.set()
        await release.wait()
        return {"state": "Ok"}

    engine._run_nodes = controlled_run

    async def case() -> None:
        flow_id = str(scheme.flows[0]["id"])
        production = asyncio.create_task(engine.trigger(flow_id))
        await entered.wait()
        runtime = engine.flows[flow_id]
        production_state = runtime.state
        production_run_id = runtime.last_run_id
        preview_result = await engine.trigger(flow_id, preview=True)
        assert preview_result["state"] == "Ok"
        assert runtime.state == production_state
        assert runtime.last_run_id == production_run_id
        assert runtime.pending == 1
        release.set()
        await production

    asyncio.run(case())


def test_preview_stores_preview_frame_without_pinning_production_source(monkeypatch: pytest.MonkeyPatch) -> None:
    import uiagent.engine.service as service_module
    from uiagent.values import ImageValue

    scheme = import_scheme(SAMPLE)
    frame_store = FrameStore()
    engine = EngineService(scheme, VariableStore(), {str(item["id"]): DataQueue(str(item["id"])) for item in scheme.project["dataQueues"]}, frame_store)

    class ImageOperator:
        def execute(self, inputs: object, parameters: object, context: RunContext) -> OperatorResult:
            return OperatorResult.ok({"image": ImageValue(np.zeros((4, 4), np.uint8), source="preview")})

    monkeypatch.setattr(service_module.registry, "get", lambda *args: ImageOperator())
    monkeypatch.setattr(frame_store, "pin_source", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("preview pinned source frame")))

    result = asyncio.run(engine.trigger(str(scheme.flows[0]["id"]), preview=True))
    assert result["state"] == "Ok"
    stored = frame_store.get(str(result["frameId"]))
    assert stored.preview is True
    assert engine.flows[str(scheme.flows[0]["id"])].last_run_id is None


def test_synthetic_gold_samples_are_repeatable_and_have_exact_area() -> None:
    from uiagent.engine.operators.core import synthetic_image

    cases = (("焊接面", 220), ("皇冠面", 450), ("外圆面", 100))
    for station, side in cases:
        hashes: set[str] = set()
        counts: set[int] = set()
        for _ in range(20):
            image = synthetic_image(station, f"20261223:{station}", 7, "ng")
            hashes.add(hashlib.sha256(image.tobytes()).hexdigest())
            counts.add(int(np.count_nonzero(image == 240)))
        assert len(hashes) == 1
        assert counts == {side * side}
        distinct = {
            hashlib.sha256(synthetic_image(station, f"20261223:{station}", sample_index, "ng").tobytes()).hexdigest()
            for sample_index in range(20)
        }
        assert len(distinct) == 20
        okay = synthetic_image(station, f"20261223:{station}", 0, "ok")
        assert int(np.var(okay)) == 0


def test_large_component_uses_external_contour_and_precise_region_geometry() -> None:
    mask = np.zeros((300, 300), np.uint8)
    cv2.ellipse(mask, (150, 150), (110, 110), 0, 0, 360, 255, -1)
    result = registry.get("indusmind.connected-components", 2).execute(
        {"image": PortValue.of(mask)}, OperatorParameters.model_validate({}), RunContext("flow")
    )
    assert result.state.value == "Ok"
    region_set = result.outputs["regions"].value
    region = region_set.regions[0]
    assert region.area > 4096
    assert len(region.contour) < 1000
    assert min(x for x, _ in region.contour) == region.bbox[0]
    assert max(x for x, _ in region.contour) == region.bbox[0] + region.bbox[2] - 1
    assert region.centroid == pytest.approx((150.0, 150.0), abs=1.0)

    displayed = RegionDisplayOperator().execute(
        {"image": PortValue.of(mask), "regions": PortValue.of(region_set)},
        OperatorParameters.model_validate({key: True for key in ("draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect")}),
        RunContext("flow"),
    )
    overlays = displayed.outputs["overlays"].value
    validator = jsonschema.Draft202012Validator(json.loads(OVERLAY_SCHEMA.read_text()))
    for overlay in overlays:
        validator.validate(overlay)
    by_kind = {overlay["kind"]: overlay for overlay in overlays}
    ellipse = by_kind["ellipse"]["geometry"]
    circle = by_kind["circle"]["geometry"]
    rotated = next(item for item in overlays if item["id"] == "rotated-0")["geometry"]["points"]
    assert (ellipse["cx"], ellipse["cy"]) == pytest.approx((150, 150), abs=1.0)
    assert sorted((ellipse["rx"], ellipse["ry"])) == pytest.approx([109, 111], abs=2.0)
    assert (circle["cx"], circle["cy"], circle["r"]) == pytest.approx((150, 150, 110), abs=2.0)
    assert len(rotated) == 4
    assert np.count_nonzero(displayed.outputs["image"].value.image) > 0


def test_one_pixel_region_display_overlays_always_conform_to_schema() -> None:
    mask = np.zeros((12, 12), np.uint8)
    mask[7, 5] = 255
    connected = registry.get("indusmind.connected-components", 2).execute(
        {"image": PortValue.of(mask)}, OperatorParameters.model_validate({}), RunContext("flow")
    )
    region_set = connected.outputs["regions"].value
    assert len(region_set.regions[0].contour) == 1
    displayed = RegionDisplayOperator().execute(
        {"image": PortValue.of(mask), "regions": PortValue.of(region_set)},
        OperatorParameters.model_validate({key: True for key in ("draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect")}),
        RunContext("flow"),
    )
    validator = jsonschema.Draft202012Validator(json.loads(OVERLAY_SCHEMA.read_text()))
    overlays = displayed.outputs["overlays"].value
    assert overlays
    for overlay in overlays:
        validator.validate(overlay)
    assert any(item["code"] == "ELLIPSE_SKIPPED" for item in displayed.diagnostics)


def test_path_mapper_normalization_and_escape_rejection(tmp_path: Path) -> None:
    mapper = PathMapper([tmp_path])
    assert mapper.resolve("a.png").parent == tmp_path
    windows_mapper = PathMapper({r"C:\Images": tmp_path})
    assert windows_mapper.resolve(r"c:\images\capture.png") == tmp_path / "capture.png"
    for value in ("../outside", "\\\\host\\share", "\\\\?\\C:\\asset", "a\x00.png"):
        with pytest.raises(PermissionError):
            mapper.resolve(value)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError):
        mapper.resolve("escape/secret.png")
    with pytest.raises(ValueError):
        PathMapper([])


def test_five_formats_are_rejected_before_decode_at_pixel_limit(monkeypatch) -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 4097, 4097) + b"\x08\x02\x00\x00\x00"
    jpeg = b"\xff\xd8\xff\xc0\x00\x11\x08" + struct.pack(">HH", 4097, 4097) + bytes(10)
    webp_vp8x = b"RIFF" + bytes(4) + b"WEBPVP8X" + bytes(8) + (4096).to_bytes(3, "little") + (4096).to_bytes(3, "little")
    webp_vp8l_bits = (4096 | (4096 << 14)).to_bytes(4, "little")
    webp_vp8l = b"RIFF" + bytes(4) + b"WEBPVP8L" + bytes(4) + b"\x2f" + webp_vp8l_bits
    webp_vp8 = b"RIFF" + bytes(4) + b"WEBPVP8 " + bytes(7) + b"\x9d\x01\x2a" + struct.pack("<HH", 4097, 4097)
    bmp = b"BM" + bytes(16) + struct.pack("<ii", 4097, 4097)
    tiff_entries = b"".join((struct.pack("<HHI", tag, 4, 1) + struct.pack("<I", size)) for tag, size in ((256, 4097), (257, 4097)))
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", 2) + tiff_entries + bytes(4)
    called = False

    def forbidden_decode(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("imdecode must not run for oversized headers")

    monkeypatch.setattr("uiagent.assets.uploads.cv2.imdecode", forbidden_decode)
    for data in (png, jpeg, webp_vp8, webp_vp8l, webp_vp8x, bmp, tiff):
        with pytest.raises(ValueError, match="16 Mpx"):
            decode_upload(data)
    assert called is False


def _overlay(kind: str, geometry: dict[str, object], **extra: object) -> dict[str, object]:
    return {"id": "fixture-1", "kind": kind, "geometry": geometry, "stroke": "#00FF00", "opacity": 1, "lineWidth": 1, **extra}


def test_overlay_frozen_schema_and_22_conformance_vectors() -> None:
    schema = json.loads(OVERLAY_SCHEMA.read_text())
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert len(schema["oneOf"]) == 7
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    point = {"x": 1, "y": 2}
    valid = [
        _overlay("rect", {"x": 0, "y": 0, "w": 1, "h": 2}),
        _overlay("point", point),
        _overlay("circle", {"cx": 2, "cy": 3, "r": 1}),
        _overlay("ellipse", {"cx": 2, "cy": 3, "rx": 2, "ry": 1, "angleDeg": 30}),
        _overlay("text", point, text="ok"),
        _overlay("polygon", {"points": [point, {"x": 2, "y": 2}, {"x": 1, "y": 3}]}),
        _overlay("polyline", {"points": [point, {"x": 2, "y": 2}]}),
        _overlay("rect", {"x": 0.5, "y": 1, "w": 1.5, "h": 3}, regionId="r1", fill="#FFFFFF"),
        _overlay("text", point, text=""),
        _overlay("polygon", {"points": [{"x": i, "y": i} for i in range(4)]}),
        _overlay("circle", {"cx": 0, "cy": 0, "r": 0.5}),
    ]
    invalid = [
        {**valid[0], "geometry": {"x": 0, "y": 0, "w": 0, "h": 1}},
        {**valid[1], "geometry": {"x": 1}},
        {**valid[2], "geometry": {"cx": 0, "cy": 0, "r": 0}},
        {**valid[3], "geometry": {"cx": 0, "cy": 0, "rx": 1, "ry": 1}},
        {key: value for key, value in valid[4].items() if key != "text"},
        {**valid[5], "geometry": {"points": [point, {"x": 2, "y": 2}]}},
        {**valid[6], "geometry": {"points": [point]}},
        {**valid[0], "unknown": True},
        {**valid[0], "stroke": "red"},
        {**valid[0], "opacity": 1.1},
        {"kind": "unknown", "x": 0},
    ]
    for payload in valid:
        validator.validate(payload)
    for payload in invalid:
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(payload)


def test_region_display_vectors_conform_to_frozen_schema() -> None:
    image = np.zeros((32, 32), np.uint8)
    region = Region(1, 100, (2, 2, 10, 10), (6.5, 6.5), tuple((x, y) for y in range(2, 12) for x in range(2, 12)))
    result = RegionDisplayOperator().execute(
        {"image": PortValue.of(image), "regions": PortValue.of(RegionSet((region,), image.shape))},
        OperatorParameters.model_validate({key: True for key in ("draw_bounding_rect", "draw_centroid", "draw_contour", "draw_convex_hull", "draw_fit_ellipse", "draw_min_circle", "draw_rotated_rect")}),
        RunContext("flow"),
    )
    validator = jsonschema.Draft202012Validator(json.loads(OVERLAY_SCHEMA.read_text()))
    overlays = result.outputs["overlays"].value
    assert {overlay["kind"] for overlay in overlays} == {"rect", "point", "polyline", "polygon", "ellipse", "circle"}
    assert len(overlays) == 7
    for overlay in overlays:
        validator.validate(overlay)


def test_manifest_schema_conformance() -> None:
    schema_path = PROJECT / "schemas/manifest/capability-manifest.schema.json"
    schema = json.loads(schema_path.read_text())
    manifest = import_scheme(PROJECT / "examples/02_定子_全局触发_TCP_算法示例版.improject").manifest()
    jsonschema.Draft202012Validator(schema).validate(manifest)


def test_manifest_schema_rejects_untyped_arrays_invalid_diagnostics_and_device_port() -> None:
    manifest = import_scheme(SAMPLE).manifest()
    validator = jsonschema.Draft202012Validator(json.loads((PROJECT / "schemas/manifest/capability-manifest.schema.json").read_text()))
    invalid = json.loads(json.dumps(manifest))
    invalid["nodes"][0]["inputPorts"] = ["image"]
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(invalid)
    invalid = json.loads(json.dumps(manifest))
    invalid["diagnostics"] = [{"code": "x", "severity": "fatal", "sourcePointer": "", "message": "x"}]
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(invalid)
    invalid = json.loads(json.dumps(manifest))
    invalid["communicationDevices"][0]["configuredPort"] = "5000"
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(invalid)
