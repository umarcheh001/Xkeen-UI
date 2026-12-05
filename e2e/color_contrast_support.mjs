// Canvas resolves CSS colour-mix and alpha colours as the browser paints them.
export async function textContrast(locator, pseudo = null) {
  return locator.evaluate((node, pseudo) => {
    const style = getComputedStyle(node, pseudo);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const background = getComputedStyle(node).backgroundColor;
    function luminance(colour) {
      ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, 1, 1);
      ctx.fillStyle = background; ctx.fillRect(0, 0, 1, 1);
      if (colour) { ctx.fillStyle = colour; ctx.fillRect(0, 0, 1, 1); }
      const rgb = [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3).map(value => {
        const s = value / 255;
        return s <= .04045 ? s / 12.92 : ((s + .055) / 1.055) ** 2.4;
      });
      return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
    }
    const bg = luminance(), fg = luminance(style.color);
    return { contrast: (Math.max(bg, fg) + .05) / (Math.min(bg, fg) + .05), backgroundLuminance: bg, color: style.color, background };
  }, pseudo);
}
