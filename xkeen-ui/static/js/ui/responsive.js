// Keep aligned with the mobile header/workspace CSS, including rotated phones.
export const MOBILE_LAYOUT_QUERY = '(max-width: 720px), (max-height: 520px) and (pointer: coarse)';

export function editorViewport() {
  const viewport = window.visualViewport;
  return { top: viewport?.offsetTop || 0, height: viewport?.height || window.innerHeight };
}

export function editorSpace(field, reserved) {
  const { top, height } = editorViewport();
  return Math.max(160, Math.round(height - Math.max(0, field.getBoundingClientRect().top - top) - reserved));
}
