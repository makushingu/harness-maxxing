// The parts of "Listen" (listen.tsx) that need no React, kept apart so that they can be tested on their own.

/** Japanese text has no voice (Piper's only one forbids commercial use): said before asking the server. A few
 *  kana in another language ("ramen (ラーメン)") do not make it Japanese: they must be a fair share of its letters. */
export function isJapanese(text: string): boolean {
  const kana = text.match(/[぀-ヿ]/g)?.length ?? 0
  if (!kana) return false
  const letters = text.match(/\p{L}/gu)?.length ?? kana
  return kana / letters > 0.2
}
