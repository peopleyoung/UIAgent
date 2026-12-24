from collections.abc import Mapping
from typing import cast

import cv2
import numpy as np

from ...state import OperatorResult, RunContext
from ...values import ImageValue, PortValue, Region, RegionSet
from ._base import BaseOperator, _as_image, _finite, _integer, _raw


def _regions_from_mask(image: np.ndarray, params: Mapping[str, object]) -> tuple[RegionSet, np.ndarray]:
    connectivity = _integer(params.get("connectivity", 8), "connectivity")
    if connectivity not in (4, 8):
        raise ValueError("connectivity must be 4 or 8")
    binary = (image > 0).astype(np.uint8)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(cast(cv2.Mat, binary), connectivity=connectivity)
    min_area = _integer(params.get("min_area", 0), "min_area")
    max_area = _integer(params.get("max_area", 4_294_967_295), "max_area")
    if min_area < 0 or max_area < 0 or min_area > max_area:
        raise ValueError("invalid area bounds")
    regions: list[Region] = []
    for label in range(1, count):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if min_area <= area <= max_area:
            component_mask = np.where(labels == label, 255, 0).astype(np.uint8)
            contours, _ = cv2.findContours(component_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            external = max(contours, key=cv2.contourArea) if contours else np.empty((0, 1, 2), dtype=np.int32)
            contour = tuple((int(point[0][0]), int(point[0][1])) for point in external)
            bbox = tuple(int(x) for x in stats[label, :4])
            centroid = tuple(float(x) for x in centroids[label])
            regions.append(Region(label, area, (bbox[0], bbox[1], bbox[2], bbox[3]), (centroid[0], centroid[1]), contour))
    if str(params.get("keep", "all")) not in {"all", "largest"}:
        raise ValueError("keep must be all or largest")
    if params.get("keep", "all") == "largest" and regions:
        regions = [min(regions, key=lambda r: (-r.area, r.label))]
    keep = {region.label for region in regions}
    filtered = np.where(np.isin(labels, tuple(keep)), 255, 0).astype(np.uint8)
    return RegionSet(tuple(regions), image.shape[:2], connectivity), filtered


class ConnectedComponentsOperator(BaseOperator):
    operator_id, contract_version = "indusmind.connected-components", 2

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            regions, filtered = _regions_from_mask(_as_image(inputs.get("image")), params)
            return {"regions": regions, "image": ImageValue(filtered, regions=regions), "region_count": len(regions)}

        return self._call(work)


class SelectShapeOperator(BaseOperator):
    operator_id, contract_version = "indusmind.select-shape", 2

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            feature = str(params.get("feature", "area"))
            if feature != "area":
                raise ValueError("only area selection is supported")
            wrapped = inputs.get("regions", inputs.get("image"))
            value: object = wrapped.value if isinstance(wrapped, PortValue) else wrapped
            region_set: RegionSet | None
            if isinstance(value, ImageValue) and value.regions is not None:
                region_set = value.regions
            else:
                value = _raw(value)
                region_set = value if isinstance(value, RegionSet) else None
            if region_set is None and isinstance(value, np.ndarray):
                region_set, _ = _regions_from_mask(value, {"connectivity": params.get("connectivity", 8), "min_area": 0, "max_area": 4_294_967_295, "keep": "all"})
            elif region_set is None:
                raise TypeError("RegionSet or image required")
            low = _finite(params.get("min", 0), "min")
            high = _finite(params.get("max", 1e12), "max")
            if low > high:
                raise ValueError("min must be <= max")
            selected = tuple(region for region in region_set.regions if low <= region.area <= high)
            result = RegionSet(selected, region_set.shape, region_set.connectivity)
            return {"selected_regions": result, "regions": result, "region_count": len(result)}

        return self._call(work)


def _overlay_base(identifier: str, kind: str, region_id: str | None = None, stroke: str = "#00FF00") -> dict[str, object]:
    result: dict[str, object] = {"id": identifier, "kind": kind, "stroke": stroke, "opacity": 1.0, "lineWidth": 1.0}
    if region_id:
        result["regionId"] = region_id
    return result


class RegionDisplayOperator(BaseOperator):
    operator_id, contract_version = "indusmind.region-display", 1

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> tuple[dict[str, object], tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
            image = _as_image(inputs.get("image"))
            regions = _raw(inputs.get("regions", inputs.get("selected_regions")))
            if not isinstance(regions, RegionSet):
                regions = RegionSet((), image.shape[:2])
            result = image.copy()
            if result.ndim == 2:
                result = cv2.cvtColor(result, cv2.COLOR_GRAY2BGR)
            overlays: list[dict[str, object]] = []
            diagnostics: list[dict[str, object]] = []
            for index, region in enumerate(regions.regions):
                rid = str(region.label)
                x, y, width, height = region.bbox
                contour = np.asarray(region.contour, dtype=np.float32).reshape((-1, 1, 2))
                pixel_corners = np.asarray(
                    ((x - 0.5, y - 0.5), (x + width - 0.5, y - 0.5), (x + width - 0.5, y + height - 0.5), (x - 0.5, y + height - 0.5)),
                    dtype=np.float32,
                )

                def bounded_contour(points: np.ndarray) -> np.ndarray:
                    flattened = points.reshape((-1, 2))
                    if len(flattened) <= 4096:
                        return flattened
                    epsilon = 0.25
                    approximated = cv2.approxPolyDP(points, epsilon, True).reshape((-1, 2))
                    while len(approximated) > 4096:
                        epsilon *= 2
                        approximated = cv2.approxPolyDP(points, epsilon, True).reshape((-1, 2))
                    return approximated

                if params.get("draw_bounding_rect", False):
                    cv2.rectangle(result, (x, y), (x + width - 1, y + height - 1), (0, 255, 0), 1)
                    overlay = _overlay_base(f"rect-{index}", "rect", rid)
                    overlay["geometry"] = {"x": x, "y": y, "w": width, "h": height}
                    overlays.append(overlay)
                if params.get("draw_centroid", False):
                    cx, cy = region.centroid
                    cv2.circle(result, (round(cx), round(cy)), 2, (0, 255, 0), -1)
                    overlay = _overlay_base(f"point-{index}", "point", rid)
                    overlay["geometry"] = {"x": cx, "y": cy}
                    overlays.append(overlay)
                if params.get("draw_rotated_rect", False):
                    points = pixel_corners if len(contour) < 2 else cv2.boxPoints(cv2.minAreaRect(contour))
                    points = np.asarray(points, dtype=np.float32).reshape((-1, 2))
                    cv2.polylines(result, [np.rint(points).astype(np.int32)], True, (0, 255, 0), 1)
                    overlay = _overlay_base(f"rotated-{index}", "polygon", rid)
                    overlay["geometry"] = {"points": [{"x": float(px), "y": float(py)} for px, py in points]}
                    overlays.append(overlay)
                if params.get("draw_contour", False):
                    contour_points = pixel_corners if len(contour) < 2 else bounded_contour(contour)
                    contour_kind = "polygon" if len(contour) < 2 else "polyline"
                    cv2.polylines(result, [np.rint(contour_points).astype(np.int32)], contour_kind == "polygon", (0, 255, 0), 1)
                    overlay = _overlay_base(f"contour-{index}", "polyline", rid)
                    if contour_kind == "polygon":
                        overlay["kind"] = "polygon"
                    overlay["geometry"] = {"points": [{"x": float(px), "y": float(py)} for px, py in contour_points]}
                    overlays.append(overlay)
                if params.get("draw_convex_hull", False):
                    hull = pixel_corners if len(contour) < 3 else bounded_contour(cv2.convexHull(contour))
                    cv2.polylines(result, [np.rint(hull).astype(np.int32)], True, (0, 255, 0), 1)
                    overlay = _overlay_base(f"hull-{index}", "polygon", rid)
                    overlay["geometry"] = {"points": [{"x": float(px), "y": float(py)} for px, py in hull]}
                    overlays.append(overlay)
                if params.get("draw_fit_ellipse", False):
                    if len(contour) < 5:
                        diagnostics.append({"severity": "warning", "code": "ELLIPSE_SKIPPED", "regionId": rid})
                    else:
                        (cx, cy), (major, minor), angle = cv2.fitEllipse(contour)
                        rx, ry = max(float(major / 2), 0.5), max(float(minor / 2), 0.5)
                        cv2.ellipse(result, (round(cx), round(cy)), (max(1, round(rx)), max(1, round(ry))), float(angle), 0, 360, (0, 255, 0), 1)
                        overlay = _overlay_base(f"ellipse-{index}", "ellipse", rid)
                        overlay["geometry"] = {"cx": float(cx), "cy": float(cy), "rx": rx, "ry": ry, "angleDeg": float(angle)}
                        overlays.append(overlay)
                if params.get("draw_min_circle", False):
                    if len(contour):
                        (cx, cy), radius = cv2.minEnclosingCircle(contour)
                    else:
                        cx, cy, radius = x + (width - 1) / 2, y + (height - 1) / 2, 0.0
                    radius = max(float(radius), 0.5)
                    cv2.circle(result, (round(cx), round(cy)), max(1, round(radius)), (0, 255, 0), 1)
                    overlay = _overlay_base(f"circle-{index}", "circle", rid)
                    overlay["geometry"] = {"cx": float(cx), "cy": float(cy), "r": radius}
                    overlays.append(overlay)
            return {"image": result, "overlays": overlays, "regions": regions, "region_count": len(regions), "overlay": {"kind": "group", "items": overlays}}, (), tuple(diagnostics)

        return self._call(work)


