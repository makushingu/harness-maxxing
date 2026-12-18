/** Presses the "Show earlier" row (Thread.tsx) of a thread (`[data-thread]`) until there is none (local pages, then
 *  the server's). True once its whole history is shown; false when the start could not be loaded (the history is in
 *  error, or still has earlier messages after 2 minutes). Agent and group threads have no `data-status`: only the
 *  button tells. */
export async function loadWholeThread(
  thread: Element,
  frame: () => Promise<unknown> = () => new Promise(requestAnimationFrame),
  now: () => number = Date.now,
): Promise<boolean> {
  const until = now() + 120_000
  let gone = 0
  while (gone < 3 && now() < until) {
    const btn = thread.querySelector<HTMLButtonElement>('[data-capture-earlier] button')
    const st = thread.getAttribute('data-status')
    // no button counts only once the history is loaded (it is absent too while it loads or after an error)
    gone = btn || (st !== null && st !== 'ready') ? 0 : gone + 1
    if (btn && !btn.disabled) btn.click()
    if (st === 'error') break
    await frame()
  }
  return gone >= 3
}
