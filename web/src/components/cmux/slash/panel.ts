/**
 * Does a terminal screen show a Claude Code panel, picker or dialog (which waits for keys and
 * holds back background updates, so the chat stops moving)? From the hint lines Claude Code
 * prints under them; then a fallback: the bottom lines mention Esc (but not "esc to interrupt",
 * which is Claude working, not a panel). The card also lets the user turn the keypad on by hand.
 */
const MARKERS: RegExp[] = [
  /\besc to (close|cancel|exit|go back|dismiss)\b/i,
  /\bto switch\b/i,
  /\benter to (select|confirm|choose|toggle)\b/i,
  /↑\s*\/\s*↓/,
  /←\s*\/\s*→/,
  /(?<!shift\+)\btab to cycle\b/i,
]

export function detectPanel(screen: string): boolean {
  if (MARKERS.some((r) => r.test(screen))) return true
  const tail = screen.split('\n').slice(-8)
  return tail.some((l) => /\bEsc\b/.test(l) && !/\besc to interrupt\b/i.test(l))
}
