export type PageToken = number | 'ellipsis'

export const ASSET_PICKER_PAGE_SIZES = [48, 96, 200] as const
export type AssetPickerPageSize = (typeof ASSET_PICKER_PAGE_SIZES)[number]

export function computeTotalPages(total: number, pageSize: number): number {
  const safeSize = Math.max(1, Math.floor(pageSize || 1))
  const safeTotal = Math.max(0, Math.floor(total || 0))
  return Math.max(1, Math.ceil(safeTotal / safeSize))
}

export function clampPage(page: number, total: number, pageSize: number): number {
  const maxPage = computeTotalPages(total, pageSize)
  const n = Math.floor(Number(page) || 1)
  return Math.min(maxPage, Math.max(1, n))
}

export function computePageRange(
  page: number,
  pageSize: number,
  itemCount: number,
  total: number,
): { start: number; end: number } {
  if (!total || !itemCount) return { start: 0, end: 0 }
  const start = (Math.max(1, page) - 1) * Math.max(1, pageSize) + 1
  const end = Math.min(total, start + itemCount - 1)
  return { start, end }
}

/** 生成紧凑页码序列：最多展示 7 个条目（首尾页 + 当前页邻近页 + 省略号） */
export function buildPageNumbers(current: number, totalPages: number): PageToken[] {
  const max = Math.max(1, Math.floor(totalPages))
  if (max <= 7) {
    return Array.from({ length: max }, (_, idx) => idx + 1)
  }
  const cur = Math.min(max, Math.max(1, Math.floor(current)))
  const tokens: PageToken[] = [1]
  let start = Math.max(2, cur - 1)
  let end = Math.min(max - 1, cur + 1)
  if (cur <= 3) {
    start = 2
    end = 4
  } else if (cur >= max - 2) {
    start = max - 3
    end = max - 1
  }
  if (start > 2) tokens.push('ellipsis')
  for (let p = start; p <= end; p++) tokens.push(p)
  if (end < max - 1) tokens.push('ellipsis')
  tokens.push(max)
  return tokens
}
