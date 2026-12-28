import { Catalog } from '@a2ui/web_core';
import type { ReactCatalogComponent } from '@a2ui/react';
import catalogJson from '../generated/vision_catalog.json';
import { REGISTRY } from './registry';

export const CATALOG_ID: string = catalogJson.catalogId;
export const CATALOG_PROTOCOL_VERSION: string = catalogJson.protocolVersion;
export const CATALOG_COMPONENT_NAMES: string[] = Object.keys(catalogJson.components);

let cached: Catalog<ReactCatalogComponent> | null = null;

/** 组件目录：id / 协议版本 / 说明都来自后端同一份 JSON，前端只补渲染实现。 */
export function boardCatalog(): Catalog<ReactCatalogComponent> {
  if (!cached) {
    cached = new Catalog<ReactCatalogComponent>(
      CATALOG_ID,
      CATALOG_PROTOCOL_VERSION,
      Object.values(REGISTRY),
      undefined,
      undefined,
      catalogJson.instructions,
    );
  }
  return cached;
}
