export type PointerPoint = {
  clientX: number;
  clientY: number;
};

/**
 * The screen point of a pointer/mouse interaction, read from a Three event's
 * underlying DOM event. Shared by every scene picker (per-mesh and batched
 * lenses) so the drag-vs-click contract has one definition.
 */
export function pointerPoint(event: {
  nativeEvent: { clientX: number; clientY: number };
}): PointerPoint {
  return { clientX: event.nativeEvent.clientX, clientY: event.nativeEvent.clientY };
}

export function isClickWithinDragTolerance(
  start: PointerPoint | null,
  end: PointerPoint,
  tolerancePx = 5,
): boolean {
  if (!start) return true;
  return (
    Math.abs(start.clientX - end.clientX) <= tolerancePx &&
    Math.abs(start.clientY - end.clientY) <= tolerancePx
  );
}

export function elementIdForSegmentId(segmentId: string): string | null {
  if (!segmentId.startsWith("duct:") && !segmentId.startsWith("pipe:")) return null;
  const lastColon = segmentId.lastIndexOf(":");
  if (lastColon <= 0) return null;
  return `element:${segmentId.slice(0, lastColon)}`;
}

export type LineHighlightTier =
  | "default"
  | "hoverElement"
  | "selectedSoft"
  | "hoverSegment"
  | "focused";

export function resolveLineHighlightTier(
  objectId: string,
  selectionId: string | null,
  hoverId: string | null,
  focusedSegmentId: string | null,
): LineHighlightTier {
  const objectElementId = elementIdForSegmentId(objectId);
  const isSelectedElement = objectElementId !== null && objectElementId === selectionId;
  if (objectId === focusedSegmentId) return "focused";
  if (isSelectedElement && objectId === hoverId) return "hoverSegment";
  if (isSelectedElement) return "selectedSoft";
  const hoverElementId = hoverId ? elementIdForSegmentId(hoverId) : null;
  if (hoverElementId !== null && hoverElementId === objectElementId) return "hoverElement";
  return "default";
}

const HIDDEN_LINE_RENDER_ORDER = -1;
const LINE_RENDER_ORDER: Record<LineHighlightTier, number> = {
  default: 0,
  hoverElement: 10,
  selectedSoft: 20,
  hoverSegment: 20,
  focused: 20,
};

/**
 * Draw order for one line; higher draws later, so it wins where two lines lie on
 * the same spot (one duct listed as supply and exhaust). Filtered-out lines go
 * under live ones. `stackOrder` (0 to <1) orders lines of the same tier.
 */
export function lineRenderOrder(
  tier: LineHighlightTier,
  hidden: boolean,
  stackOrder: number,
): number {
  return (hidden ? HIDDEN_LINE_RENDER_ORDER : LINE_RENDER_ORDER[tier]) + stackOrder;
}

const SAME_SPOT_TOLERANCE_M = 1e-6;

type PointerHit = {
  distance: number;
  object: { renderOrder: number; userData: Record<string, unknown> };
};

/**
 * Orders pointer hits so that, where duct or pipe lines lie on the same spot, the
 * one drawn on top comes first. R3F keeps mount order there, which need not be
 * the visible one. Every other hit keeps its place: R3F already ranked it, with
 * the camera gizmo ahead of nearer model objects.
 */
export function topDrawnLineFirst<Hit extends PointerHit>(hits: Hit[]): Hit[] {
  const ordered: Hit[] = [];
  for (const hit of hits) {
    let at = ordered.length;
    while (at > 0 && isDrawnOverLine(hit, ordered[at - 1])) at -= 1;
    ordered.splice(at, 0, hit);
  }
  return ordered;
}

function isDrawnOverLine(hit: PointerHit, other: PointerHit | undefined): boolean {
  return (
    other !== undefined &&
    "modelObjectId" in hit.object.userData &&
    "modelObjectId" in other.object.userData &&
    Math.abs(hit.distance - other.distance) <= SAME_SPOT_TOLERANCE_M &&
    hit.object.renderOrder > other.object.renderOrder
  );
}

/**
 * Highlighted lines skip the depth test. They are wider than a plain line on the
 * same spot, so their depths differ and the plain one would show through.
 */
export function isElevatedLineHighlightTier(tier: LineHighlightTier): boolean {
  return tier !== "default";
}
