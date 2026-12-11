// The pages of a long PDF that are really built: those around the page on screen, the others kept as empty space
// (one box per page of a 50,000-page file took 15 s and 500 MB before the first page showed).
export const PDF_WINDOW = 40

/** The first and last page to build (1-based, inclusive) when page `page` of `pages` is on screen. */
export function pdfWindow(pages: number, page: number, span = PDF_WINDOW): { first: number; last: number } {
  if (pages <= 2 * span + 1) return { first: 1, last: pages }
  const first = Math.max(1, Math.min(page - span, pages - 2 * span))
  return { first, last: first + 2 * span }
}
