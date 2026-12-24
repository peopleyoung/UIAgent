import fixtures from '../../../../schemas/a2ui/conformance.json'
import { AgentToRendererMessageSchema } from '@a2ui/web_core/v1_0'
import { componentSchemas, componentId, defaultProps, overlaySchema, validateGrid, type GridItemSpec, type VisionComponentName } from './schemas'
import { validateCatalogComponent } from '../../a2ui/catalog'
import { describe, expect, it } from 'vitest'

describe('Vision Catalog Zod conformance', () => {
  it.each(fixtures.componentIds)('checks XID ComponentId $value', ({ value, valid }) => {
    expect(componentId.safeParse(value).success).toBe(valid)
  })

  it.each(fixtures.catalogs)('checks explicit Catalog selection for $component.component', ({ component, valid }) => {
    expect(validateCatalogComponent(component)).toBe(valid)
  })

  it.each(fixtures.components)('shares 9-component conformance vector $name', ({ component, valid }) => {
    expect(validateCatalogComponent(component as Record<string, unknown>)).toBe(valid)
  })

  it.each(fixtures.messages)('accepts standard v1.0 message envelope $version', (message) => {
    expect(AgentToRendererMessageSchema.safeParse(message).success).toBe(true)
  })

  it.each(Object.entries(componentSchemas) as [VisionComponentName, (typeof componentSchemas)[VisionComponentName]][])('strictly validates %s and dynamic binding', (name, schema) => {
    expect(schema.safeParse(defaultProps[name]).success).toBe(true)
    expect(schema.safeParse({ ...defaultProps[name], unsafeExtra: 'no' }).success).toBe(false)
    const dynamicField: Record<VisionComponentName, [string, unknown]> = {
      GridLayout: ['gap', { '@path': '/layout/gap' }],
      VisionImageView: ['frameId', { '@path': '/frame/id' }],
      OkNgLamp: ['value', { '@path': '/result/ok' }],
      KpiMetricTile: ['label', { '@path': '/metric/label' }],
      TrendChart: ['title', { '@path': '/chart/title' }],
      InspectionTable: ['rows', { '@path': '/table/rows' }],
      CommStatusBadge: ['status', { '@path': '/communication/status' }],
      TriggerButton: ['label', { '@path': '/trigger/label' }],
      ParamControlPanel: ['title', { '@path': '/panel/title' }],
    }
    const [field, binding] = dynamicField[name]
    expect(schema.safeParse({ ...defaultProps[name], [field]: binding }).success).toBe(true)
  })

  it.each(fixtures.overlays)('shares Overlay conclusion for $id', ({ valid, ...overlay }) => {
    expect(overlaySchema.safeParse(overlay).success).toBe(valid)
  })

  it('rejects shared fractional VisionImageView counters and sub-unit table widths', () => {
    const vectors = fixtures.boundaries
    for (const vector of vectors) {
      const component = vector.component as Record<string, unknown>
      expect(validateCatalogComponent(component)).toBe(false)
    }
  })

  it.each(fixtures.grid)('checks shared GridLayout vector $valid', (fixture) => {
    const idsValid = fixture.items.every((item) => componentId.safeParse(item.componentId).success)
    const valid = idsValid && validateGrid(fixture.items as GridItemSpec[], fixture.columns, fixture.rows)
    expect(valid).toBe(fixture.valid)
  })
})
