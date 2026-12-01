// A point of the picture shown -> pixels of the device's picture (its natural size), as Harness Link expects. Outside
// the picture: null, unless `clamp` (the end of a drag that left it: the swipe goes to the edge, it is no tap).
type Box = { left: number; top: number; width: number; height: number }

export function picturePoint(cx: number, cy: number, r: Box, nw: number, nh: number, clamp = false) {
  if (!nw || !nh || !r.width || !r.height) return null
  let x = Math.round(((cx - r.left) / r.width) * nw)
  let y = Math.round(((cy - r.top) / r.height) * nh)
  if (x < 0 || y < 0 || x > nw || y > nh) {
    if (!clamp) return null
    x = Math.min(nw, Math.max(0, x))
    y = Math.min(nh, Math.max(0, y))
  }
  return { x, y, sw: nw, sh: nh }
}
