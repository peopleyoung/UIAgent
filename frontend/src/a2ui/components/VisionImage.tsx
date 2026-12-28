import { useEffect, useState } from 'react';
import type { ReactA2uiComponentProps } from '@a2ui/react';
import type { GridLayout } from '../../api/types';
import { asArray, asNumber, asRecord, asString } from '../values';
import { CardShell } from './CardShell';
import { lampState } from './OkNgLamp';

export interface VisionImageProps {
  title?: unknown;
  caption?: unknown;
  imageId?: unknown;
  imageUrl?: unknown;
  overlays?: unknown;
  status?: unknown;
  verdict?: unknown;
  showOverlays?: unknown;
  layout?: GridLayout;
}

export type VisionBadgeTone = 'ok' | 'ng' | 'error';

export interface VisionBadge {
  text: string;
  tone: VisionBadgeTone;
}

/** 右下角徽标：执行异常优先，其次真实判定；没有判定结果时不给无意义的执行状态码。 */
export function visionBadge(status: unknown, verdict: unknown): VisionBadge | null {
  if (asString(status).trim().toLowerCase() === 'error') return { text: '执行异常', tone: 'error' };
  const state = lampState(verdict);
  if (state === 'ok') return { text: 'OK', tone: 'ok' };
  if (state === 'ng') return { text: 'NG', tone: 'ng' };
  return null;
}

export interface OverlayShapeView {
  kind: string;
  x: number;
  y: number;
  w: number;
  h: number;
  points: Array<[number, number]>;
  text: string;
  tone: string;
}

export function normalizeShapes(value: unknown): OverlayShapeView[] {
  const result: OverlayShapeView[] = [];
  for (const raw of asArray(value)) {
    const record = asRecord(raw);
    if (!record) continue;
    const kind = asString(record.kind, 'rect');
    const points: Array<[number, number]> = [];
    for (const point of asArray(record.points)) {
      if (Array.isArray(point) && point.length >= 2) {
        const px = asNumber(point[0]);
        const py = asNumber(point[1]);
        if (px !== null && py !== null) points.push([px, py]);
      }
    }
    result.push({
      kind,
      x: asNumber(record.x) ?? 0,
      y: asNumber(record.y) ?? 0,
      w: asNumber(record.w) ?? 0,
      h: asNumber(record.h) ?? 0,
      points,
      text: asString(record.text),
      tone: asString(record.tone, 'info'),
    });
  }
  return result;
}

function OverlaySvg({ shapes, width, height }: { shapes: OverlayShapeView[]; width: number; height: number }) {
  return (
    <svg className="vision-overlay" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="xMidYMid meet">
      {shapes.map((shape, index) => {
        const tone = `tone-${shape.tone}`;
        if (shape.kind === 'polygon' && shape.points.length > 1) {
          return (
            <polygon
              key={index}
              className={`overlay-shape ${tone}`}
              points={shape.points.map(([px, py]) => `${px},${py}`).join(' ')}
            />
          );
        }
        if (shape.kind === 'point') {
          return <circle key={index} className={`overlay-shape ${tone}`} cx={shape.x} cy={shape.y} r={Math.max(2, width / 200)} />;
        }
        if (shape.kind === 'label') {
          return (
            <text key={index} className={`overlay-label ${tone}`} x={shape.x} y={shape.y}>
              {shape.text}
            </text>
          );
        }
        return (
          <rect key={index} className={`overlay-shape ${tone}`} x={shape.x} y={shape.y} width={shape.w} height={shape.h} />
        );
      })}
    </svg>
  );
}

const EXPIRED_TEXT = '图像帧已失效，请重新执行';

/** 有 URL 且未加载失败才渲染图像；帧已被淘汰（后端把 imageUrl 置空）时按失效处理。 */
export function visionBodyState(url: string, imageId: string, failed: boolean): 'image' | 'expired' | 'empty' {
  if (url && !failed) return 'image';
  if (failed || (imageId && !url)) return 'expired';
  return 'empty';
}

export function VisionImageView({ props }: ReactA2uiComponentProps<VisionImageProps>) {
  const title = asString(props.title);
  const caption = asString(props.caption);
  const url = asString(props.imageUrl);
  const imageId = asString(props.imageId);
  const badge = visionBadge(props.status, props.verdict);
  const shapes = normalizeShapes(props.overlays);
  const showOverlays = props.showOverlays !== false;
  const [natural, setNatural] = useState<{ w: number; h: number } | null>(null);
  const [failed, setFailed] = useState(false);
  const [zoom, setZoom] = useState(false);

  useEffect(() => {
    setFailed(false);
    setNatural(null);
  }, [url, imageId]);

  useEffect(() => {
    if (!zoom) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setZoom(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [zoom]);

  const bodyState = visionBodyState(url, imageId, failed);
  const body =
    bodyState === 'image' ? (
      <div className="vision-frame" onClick={() => setZoom(true)} role="button" tabIndex={0} aria-label={`放大查看 ${title}`}>
        <img
          className="vision-img"
          src={url}
          alt={title}
          data-image-id={imageId}
          onLoad={(event) =>
            setNatural({ w: event.currentTarget.naturalWidth || 1, h: event.currentTarget.naturalHeight || 1 })
          }
          onError={() => setFailed(true)}
        />
        {showOverlays && shapes.length > 0 && natural ? (
          <OverlaySvg shapes={shapes} width={natural.w} height={natural.h} />
        ) : null}
        {badge ? <span className={`vision-status is-${badge.tone}`}>{badge.text}</span> : null}
      </div>
    ) : bodyState === 'expired' ? (
      <div className="card-empty is-error">{EXPIRED_TEXT}</div>
    ) : (
      <div className="card-empty">暂无图像</div>
    );

  return (
    <CardShell title={title} subtitle={caption} layout={props.layout} className="card-image">
      {body}
      {zoom && url ? (
        <div className="lightbox" onClick={() => setZoom(false)} role="dialog" aria-label="图像预览">
          <img className="lightbox-img" src={url} alt={title} />
          <button type="button" className="lightbox-close" onClick={() => setZoom(false)}>
            关闭
          </button>
        </div>
      ) : null}
    </CardShell>
  );
}
