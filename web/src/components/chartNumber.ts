/** Preserve the original table cell for display; use a ratio for percentages. */
export function chartNumber(cell: string | undefined): number | null {
  const text = cell?.trim().replace(/[０-９．＋－％]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xfee0)).replace(/−/g, '-')
  if (!text || !/^[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?%?$/i.test(text)) return null
  const value = Number(text.replace(/,/g, '').replace(/%$/, '')) / (text.endsWith('%') ? 100 : 1)
  return Number.isFinite(value) ? value : null
}
