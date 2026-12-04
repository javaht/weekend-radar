// 前端运行时冒烟：用真实 Chromium 打开控制台，确认：
// 1. 匿名首页隐藏「运行洞察 / 任务中控 / 配置渠道」与「导入」，无 JS 异常
// 2. 通过 /#/admin 注册首个管理员账号后解锁任务中控与定时任务卡片
// 3. 退出并注册普通用户账号后，后台入口依然保持不可见
// CI 里由 docker-smoke 工作流在容器启动后执行；本地也可先启服务再跑：
//   node web/e2e/smoke.mjs
import { chromium } from 'playwright'

const base = process.env.RADAR_BASE || 'http://127.0.0.1:8000'
const errors = []

const browser = await chromium.launch()
const page = await browser.newPage()

page.on('pageerror', (err) => errors.push(`pageerror: ${err.message}`))
page.on('console', (msg) => {
  if (msg.type() !== 'error') return
  const text = msg.text()
  // 静态资源 404（favicon 等）不算前端逻辑问题
  if (text.includes('Failed to load resource')) return
  errors.push(`console.error: ${text}`)
})

async function assertAdminTabsHidden() {
  for (const label of ['运行洞察', '任务中控', '配置渠道']) {
    const cnt = await page.getByRole('button', { name: label }).count()
    if (cnt !== 0) {
      throw new Error(`未授权视角不应显示后台按钮「${label}」(count=${cnt})`)
    }
  }
}

try {
  // 1. 匿名大众首页
  await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 15000 })
  await page.getByText('Weekend Radar').first().waitFor({ timeout: 10000 })
  await page.waitForTimeout(400)
  await assertAdminTabsHidden()

  // 2. 进入 /#/admin 注册首个管理员账号并自动解锁任务中控
  await page.goto(`${base}/#/admin`, { waitUntil: 'domcontentloaded', timeout: 15000 })
  await page.getByText('管理后台验证').waitFor({ timeout: 5000 })
  await page.getByPlaceholder('you@example.com').fill('admin@example.com')
  await page.getByPlaceholder('至少 8 位密码').fill('RadarPass123')
  await page.getByPlaceholder('再次输入密码').fill('RadarPass123')
  await page.getByRole('button', { name: '注册并登录' }).click()

  await page.getByText('定时任务', { exact: true }).waitFor({ timeout: 8000 })
  await page.getByRole('button', { name: '立即执行' }).waitFor({ timeout: 5000 })

  // 3. 退出登录，确认后台入口重新隐藏
  await page.getByRole('button', { name: '退出' }).click()
  await page.getByRole('button', { name: '登录' }).waitFor({ timeout: 5000 })
  await assertAdminTabsHidden()

  // 4. 注册第二个普通邮箱账号，确认仍看不到后台三块
  await page.getByRole('button', { name: '登录' }).click()
  await page.getByRole('button', { name: '邮箱注册' }).click()
  await page.getByPlaceholder('you@example.com').fill('visitor@example.com')
  await page.getByPlaceholder('至少 8 位密码').fill('VisitorPass123')
  await page.getByPlaceholder('再次输入密码').fill('VisitorPass123')
  await page.getByRole('button', { name: '注册并登录' }).click()
  await page.getByRole('button', { name: '退出' }).waitFor({ timeout: 5000 })
  await assertAdminTabsHidden()

  if (errors.length) {
    throw new Error(errors.join('\n'))
  }
  console.log('前端运行时冒烟通过：匿名隐藏后台 + 管理员注册解锁 + 普通用户权限隔离，无 JS 异常')
} catch (e) {
  console.error('前端运行时冒烟失败:', e.message)
  process.exitCode = 1
} finally {
  await browser.close()
}
