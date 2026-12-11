/** A long PDF mounts only the pages around the one read (WINDOW on each side); the others are one empty block above
 *  and one below, as tall as their pages (first page's shape): 50 000 pages no longer make 50 000 boxes. */
const MANY = 200
const WINDOW = 30

/** The pages mounted for `page` of `pages`: [first, last] (1-based). */
export function pageWindow(page: number, pages: number): [number, number] {
  if (pages <= MANY) return [1, pages]
  const first = Math.max(1, Math.min(page - WINDOW, pages - 2 * WINDOW))
  return [first, Math.min(pages, first + 2 * WINDOW)]
}
