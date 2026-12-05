import { api, type ComboPlanItem, type ComboPlanResponse } from '../api/client'

export interface ShareCardOptions {
  slogan: string
  hidePrice: boolean
}

export interface ShareCardOutput {
  dataUrl: string
  blob: Blob | null
  width: number
  height: number
}

const F_SANS = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif'
const F_MONO = 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace'

export function defaultInviteSlogan(plan: ComboPlanResponse): string {
  const dist = plan.district || (plan.districts && plan.districts[0]) || ''
  const day = plan.day === 'sun' ? '周日' : '周末'
  if (dist) {
    return `${day}${dist}顺路局，要不要一起去？`
  }
  return `${plan.city}${day}逛展看演出，一起出门吗？`
}

function cleanPosterTitle(name: string, city: string): string {
  let t = (name || '').trim()
  if (city) {
    const prefixes = [`${city}·`, `【${city}】`, `[${city}]`, `${city}站·`, `${city} `]
    for (const p of prefixes) {
      if (t.startsWith(p)) {
        t = t.slice(p.length).trim()
      }
    }
  }
  return t || name || '周末活动'
}

function cleanPosterVenue(venue: string): string {
  let v = (venue || '').trim()
  if (!v) return '地点待定'
  v = v.replace(/[（(]详细地址报名入群后可见[）)]/g, ' · 报名后见详址')
  v = v.replace(/\s+/g, ' ').trim()
  return v
}

function cleanWeatherBadge(summary: string): string {
  if (!summary) return ''
  // 去掉系统 emoji，取首段简洁天气（如 "六 小毛雨 3~5°C"）
  const firstPart = summary.split('·')[0].trim()
  const cleaned = firstPart
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\uFE0F]/gu, '')
    .replace(/\s+/g, ' ')
    .trim()
  return cleaned.replace(/^(周?[六日])\s+/, '$1 ')
}

function conciseDistrictBadge(plan: ComboPlanResponse): string {
  if (plan.cross_district) return '跨区行程'
  if (plan.district) return `${plan.district} · 同区顺路`
  if (plan.districts && plan.districts.length === 1) return `${plan.districts[0]} · 同区顺路`
  return '顺路推荐'
}

function conciseBudgetBadge(hint: string): string {
  if (!hint) return ''
  if (hint.includes('全程免费')) return '全程免费'
  const m = hint.match(/¥\s*\d+\+?/)
  if (m) return `${m[0].replace(/\s+/g, '')} 起`
  return hint.replace(/预计人均最低\s*/, '')
}

function shortDateSpan(sd: string, ed: string): string {
  const f = (s: string) => (s && s.length >= 10 ? s.slice(5) : s || '')
  const a = f(sd)
  const b = f(ed)
  if (!a) return ''
  return b && b !== a ? `${a}~${b}` : a
}

function loadImageWithTimeout(src: string, timeoutMs = 8000): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image()
    let done = false
    const finish = (val: HTMLImageElement | null) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve(val)
    }
    const timer = window.setTimeout(() => finish(null), timeoutMs)
    img.onload = () => finish(img.naturalWidth > 0 ? img : null)
    img.onerror = () => finish(null)
    img.src = src
  })
}

function roundRectPath(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const rr = Math.min(r, w / 2, h / 2)
  ctx.beginPath()
  ctx.moveTo(x + rr, y)
  ctx.arcTo(x + w, y, x + w, y + h, rr)
  ctx.arcTo(x + w, y + h, x, y + h, rr)
  ctx.arcTo(x, y + h, x, y, rr)
  ctx.arcTo(x, y, x + w, y, rr)
  ctx.closePath()
}

function drawImageCover(ctx: CanvasRenderingContext2D, img: HTMLImageElement, x: number, y: number, w: number, h: number) {
  const iw = img.naturalWidth || img.width
  const ih = img.naturalHeight || img.height
  if (!iw || !ih) return
  const scale = Math.max(w / iw, h / ih)
  const sw = w / scale
  const sh = h / scale
  const sx = (iw - sw) / 2
  const sy = (ih - sh) / 2
  ctx.drawImage(img, sx, sy, sw, sh, x, y, w, h)
}

function drawFallbackCover(
  ctx: CanvasRenderingContext2D,
  item: ComboPlanItem,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  const palettes: Record<string, [string, string, string]> = {
    concert: ['#3A1C1A', '#8C3B2B', '#F2B872'],
    theater: ['#2B1E2E', '#6D3554', '#E6A4B4'],
    comedy: ['#2E2114', '#94561E', '#F7C873'],
    exhibition: ['#162621', '#2E5A4C', '#C7E0D3'],
    tech: ['#0E1B2E', '#1E406D', '#8AC6F2'],
    acg: ['#1B1838', '#4F3E8E', '#F4A2C4'],
    market: ['#2C2418', '#7D5C34', '#E9C893'],
  }
  const [c1, c2, glow] = palettes[item.genre] || ['#1F2430', '#3E4B63', '#D6B88A']

  ctx.save()
  roundRectPath(ctx, x, y, w, h, r)
  ctx.clip()

  const g = ctx.createLinearGradient(x, y, x + w, y + h)
  g.addColorStop(0, c1)
  g.addColorStop(1, c2)
  ctx.fillStyle = g
  ctx.fillRect(x, y, w, h)

  const rg = ctx.createRadialGradient(x + w * 0.72, y + h * 0.28, 4, x + w * 0.72, y + h * 0.28, w * 0.85)
  rg.addColorStop(0, glow)
  rg.addColorStop(1, 'rgba(0,0,0,0)')
  ctx.globalAlpha = 0.42
  ctx.fillStyle = rg
  ctx.fillRect(x, y, w, h)
  ctx.globalAlpha = 1

  // 极简抽象装饰弧线与品类简称
  ctx.strokeStyle = 'rgba(255,255,255,0.22)'
  ctx.lineWidth = 2
  ctx.beginPath()
  ctx.arc(x + w * 0.22, y + h * 0.82, w * 0.52, -Math.PI * 0.55, 0)
  ctx.stroke()

  const tag = (item.genre_label || item.slot || '活动').slice(0, 4)
  ctx.fillStyle = 'rgba(255,255,255,0.88)'
  ctx.font = `600 20px ${F_SANS}`
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(tag, x + w / 2, y + h / 2)
  ctx.restore()
}

function drawBlurredBackdrop(ctx: CanvasRenderingContext2D, img: HTMLImageElement | null, w: number, h: number) {
  ctx.fillStyle = '#141210'
  ctx.fillRect(0, 0, w, h)

  if (img) {
    // 兼顾不支持 ctx.filter 的 WebKit：先缩放到极小离屏画布再放大形成自然高斯模糊
    const tiny = document.createElement('canvas')
    tiny.width = 48
    tiny.height = Math.max(48, Math.round((48 * h) / w))
    const tc = tiny.getContext('2d')
    if (tc) {
      tc.imageSmoothingEnabled = true
      drawImageCover(tc, img, 0, 0, tiny.width, tiny.height)
      ctx.save()
      ctx.imageSmoothingEnabled = true
      if ('filter' in ctx) {
        ctx.filter = 'blur(36px) saturate(1.45) brightness(0.62)'
      }
      ctx.drawImage(tiny, -60, -60, w + 120, h + 120)
      ctx.restore()
    }
  } else {
    const g = ctx.createLinearGradient(0, 0, w * 0.6, h)
    g.addColorStop(0, '#2B1F1B')
    g.addColorStop(0.5, '#1B2234')
    g.addColorStop(1, '#111216')
    ctx.fillStyle = g
    ctx.fillRect(0, 0, w, h)

    const orb1 = ctx.createRadialGradient(w * 0.85, h * 0.12, 10, w * 0.85, h * 0.12, 360)
    orb1.addColorStop(0, 'rgba(235, 138, 76, 0.36)')
    orb1.addColorStop(1, 'rgba(235, 138, 76, 0)')
    ctx.fillStyle = orb1
    ctx.fillRect(0, 0, w, h)

    const orb2 = ctx.createRadialGradient(w * 0.15, h * 0.45, 10, w * 0.15, h * 0.45, 380)
    orb2.addColorStop(0, 'rgba(99, 128, 224, 0.28)')
    orb2.addColorStop(1, 'rgba(99, 128, 224, 0)')
    ctx.fillStyle = orb2
    ctx.fillRect(0, 0, w, h)
  }

  const vig = ctx.createLinearGradient(0, 0, 0, h)
  vig.addColorStop(0, 'rgba(14,13,12,0.34)')
  vig.addColorStop(0.55, 'rgba(14,13,12,0.62)')
  vig.addColorStop(1, 'rgba(11,10,10,0.88)')
  ctx.fillStyle = vig
  ctx.fillRect(0, 0, w, h)
}

function wrapLines(ctx: CanvasRenderingContext2D, text: string, maxW: number, maxLines?: number): string[] {
  const lines: string[] = []
  let cur = ''
  for (const ch of String(text || '')) {
    const test = cur + ch
    if (ctx.measureText(test).width > maxW && cur.length > 0) {
      lines.push(cur)
      cur = ch
      if (maxLines && lines.length >= maxLines) break
    } else {
      cur = test
    }
  }
  if (cur && (!maxLines || lines.length < maxLines)) {
    lines.push(cur)
  } else if (maxLines && lines.length === maxLines && cur) {
    let last = lines[maxLines - 1]
    while (last.length > 1 && ctx.measureText(`${last}…`).width > maxW) {
      last = last.slice(0, -1)
    }
    lines[maxLines - 1] = `${last}…`
  }
  return lines
}

function drawPill(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  text: string,
  opts: { bg: string; fg: string; border?: string; font?: string; padX?: number; height?: number },
): number {
  ctx.save()
  ctx.font = opts.font || `500 22px ${F_SANS}`
  const padX = opts.padX ?? 20
  const h = opts.height ?? 44
  const w = ctx.measureText(text).width + padX * 2
  roundRectPath(ctx, x, y, w, h, h / 2)
  ctx.fillStyle = opts.bg
  ctx.fill()
  if (opts.border) {
    ctx.strokeStyle = opts.border
    ctx.lineWidth = 2
    ctx.stroke()
  }
  ctx.fillStyle = opts.fg
  ctx.textBaseline = 'middle'
  ctx.fillText(text, x + padX, y + h / 2 + 1)
  ctx.restore()
  return w
}

export async function renderLiquidGlassShareCard(
  plan: ComboPlanResponse,
  options: ShareCardOptions,
): Promise<ShareCardOutput> {
  const items = plan.items || []
  const covers = await Promise.all(
    items.map((it) => {
      if (it.id && it.cover_url) {
        return loadImageWithTimeout(api.buildEventCoverUrl(it.id))
      }
      return Promise.resolve(null)
    }),
  )
  const heroCover = covers.find((c): c is HTMLImageElement => c !== null) || null

  const W = 780
  const padX = 48
  const cardW = W - padX * 2
  const headerH = 242
  const crossDayH = plan.cross_day ? 76 : 0
  const boxH = 196
  const gap = 22
  const itemsH = items.length > 0 ? items.length * boxH + (items.length - 1) * gap : 120
  const footerH = 132
  const H = headerH + crossDayH + itemsH + footerH

  const canvas = document.createElement('canvas')
  canvas.width = W
  canvas.height = H
  const ctx = canvas.getContext('2d')
  if (!ctx) {
    return { dataUrl: '', blob: null, width: W, height: H }
  }

  drawBlurredBackdrop(ctx, heroCover, W, H)

  // 顶部眉标与主标题
  ctx.textBaseline = 'top'
  ctx.fillStyle = 'rgba(255,255,255,0.72)'
  ctx.font = `500 22px ${F_MONO}`
  const distTag = plan.district ? `${plan.city} · ${plan.district}` : plan.city
  ctx.fillText(distTag, padX, 46)
  if (plan.date_label) {
    const dw = ctx.measureText(plan.date_label).width
    ctx.fillText(plan.date_label, W - padX - dw, 46)
  }

  ctx.fillStyle = '#FFFFFF'
  ctx.font = `700 50px ${F_SANS}`
  const dayWord = plan.day === 'sun' ? '周日' : plan.day === 'sat' ? '周六' : '周末'
  const heroTitle = plan.district && !plan.cross_district
    ? `${dayWord} · ${plan.district}顺路局`
    : `${plan.city} · ${dayWord}约伴行程`
  ctx.fillText(heroTitle, padX, 86)

  // 胶囊信息行（最多 3 枚，简洁不拥挤）
  let px = padX
  const pillY = 162
  const wBadge = cleanWeatherBadge(plan.weather_summary)
  if (wBadge) {
    px += drawPill(ctx, px, pillY, wBadge, {
      bg: 'rgba(255,255,255,0.14)',
      border: 'rgba(255,255,255,0.22)',
      fg: 'rgba(255,255,255,0.95)',
    }) + 12
  }
  const dBadge = conciseDistrictBadge(plan)
  if (dBadge) {
    px += drawPill(ctx, px, pillY, dBadge, {
      bg: plan.cross_district ? 'rgba(245, 158, 11, 0.20)' : 'rgba(255,255,255,0.14)',
      border: plan.cross_district ? 'rgba(252, 211, 77, 0.34)' : 'rgba(255,255,255,0.22)',
      fg: 'rgba(255,255,255,0.95)',
    }) + 12
  }
  if (!options.hidePrice) {
    const bBadge = conciseBudgetBadge(plan.budget_hint)
    if (bBadge && px + 140 < W - padX) {
      drawPill(ctx, px, pillY, bBadge, {
        bg: 'rgba(245, 158, 11, 0.26)',
        border: 'rgba(252, 211, 77, 0.34)',
        fg: '#FDE68A',
      })
    }
  }

  let curY = headerH

  // 跨天提醒（仅当跨天时展示）
  if (plan.cross_day) {
    roundRectPath(ctx, padX, curY, cardW, 54, 18)
    ctx.fillStyle = 'rgba(245, 158, 11, 0.16)'
    ctx.fill()
    ctx.strokeStyle = 'rgba(252, 211, 77, 0.32)'
    ctx.lineWidth = 1.5
    ctx.stroke()
    ctx.fillStyle = '#FDE68A'
    ctx.font = `500 20px ${F_SANS}`
    ctx.textBaseline = 'middle'
    ctx.fillText('提示：所选活动分布在不同日期，出行前请核对各自场次时间', padX + 20, curY + 27)
    ctx.textBaseline = 'top'
    curY += crossDayH
  }

  // 玻璃条目卡片
  items.forEach((it, idx) => {
    roundRectPath(ctx, padX, curY, cardW, boxH, 32)
    ctx.fillStyle = 'rgba(255,255,255,0.11)'
    ctx.fill()
    ctx.strokeStyle = 'rgba(255,255,255,0.22)'
    ctx.lineWidth = 2
    ctx.stroke()

    const imgX = padX + 24
    const imgY = curY + 20
    const imgW = 132
    const imgH = 156
    const cov = covers[idx]
    if (cov) {
      ctx.save()
      roundRectPath(ctx, imgX, imgY, imgW, imgH, 22)
      ctx.clip()
      drawImageCover(ctx, cov, imgX, imgY, imgW, imgH)
      ctx.restore()
      ctx.save()
      roundRectPath(ctx, imgX, imgY, imgW, imgH, 22)
      ctx.strokeStyle = 'rgba(255,255,255,0.22)'
      ctx.lineWidth = 2
      ctx.stroke()
      ctx.restore()
    } else {
      drawFallbackCover(ctx, it, imgX, imgY, imgW, imgH, 22)
    }

    const tx = imgX + imgW + 26
    const rightEdge = padX + cardW - 26
    const maxTW = rightEdge - tx

    const span = shortDateSpan(it.start_date, it.end_date)
    const slotMeta = [it.slot, it.genre_label, span].filter(Boolean).slice(0, 2).join(' · ')
    ctx.fillStyle = 'rgba(255,255,255,0.75)'
    ctx.font = `500 22px ${F_SANS}`
    ctx.fillText(slotMeta, tx, imgY + 6)

    if (!options.hidePrice && it.price) {
      const isFree = it.price.includes('免费')
      ctx.fillStyle = isFree ? '#6EE7B7' : '#FDE68A'
      ctx.font = `600 22px ${F_MONO}`
      const pw = ctx.measureText(it.price).width
      ctx.fillText(it.price, rightEdge - pw, imgY + 6)
    }

    const title = (it.short_title && it.short_title.trim()) || cleanPosterTitle(it.name, plan.city)
    ctx.fillStyle = '#FFFFFF'
    ctx.font = `600 27px ${F_SANS}`
    const lines = wrapLines(ctx, title, maxTW, 2)
    let ly = imgY + 46
    lines.forEach((l) => {
      ctx.fillText(l, tx, ly)
      ly += 36
    })

    const venue = cleanPosterVenue(it.venue)
    ctx.fillStyle = 'rgba(255,255,255,0.65)'
    ctx.font = `400 22px ${F_SANS}`
    const vLines = wrapLines(ctx, venue, maxTW, 1)
    ctx.fillText(vLines[0] || venue, tx, imgY + 126)

    curY += boxH + gap
  })

  // 底部毛玻璃约伴条
  const fy = curY + 8
  roundRectPath(ctx, padX, fy, cardW, 82, 28)
  ctx.fillStyle = 'rgba(255,255,255,0.10)'
  ctx.fill()
  ctx.strokeStyle = 'rgba(255,255,255,0.20)'
  ctx.lineWidth = 2
  ctx.stroke()

  ctx.textBaseline = 'middle'
  const slogan = options.slogan.trim() || defaultInviteSlogan(plan)
  ctx.fillStyle = 'rgba(255,255,255,0.95)'
  ctx.font = `500 24px ${F_SANS}`
  const wm = 'RADAR'
  ctx.font = `500 22px ${F_MONO}`
  const wmW = ctx.measureText(wm).width
  ctx.fillStyle = 'rgba(255,255,255,0.60)'
  ctx.fillText(wm, padX + cardW - 28 - wmW, fy + 41)

  ctx.fillStyle = 'rgba(255,255,255,0.95)'
  ctx.font = `500 24px ${F_SANS}`
  const sLines = wrapLines(ctx, slogan, cardW - 56 - wmW - 24, 1)
  ctx.fillText(sLines[0] || slogan, padX + 28, fy + 41)

  const dataUrl = canvas.toDataURL('image/png')
  const blob = await new Promise<Blob | null>((resolve) => {
    canvas.toBlob((b) => resolve(b), 'image/png')
  })
  return { dataUrl, blob, width: W, height: H }
}
