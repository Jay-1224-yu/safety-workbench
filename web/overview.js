import { $, api, can, empty, esc, icon, monitorLink, opt, path, projectName, state, table } from './base.js'

const titles = { screen: '安全监管大屏', safety: '全域安全态势', risks: '风险隐患治理', devices: '设备监管' }
const periods = { day: '今日', month: '本月', year: '本年', all: '全部时间' }
const filters = { city: '', district: '', period: 'year', q: '' }
const refreshSeconds = 30, rotationSeconds = 4
let filterUser
const number = (v) => v == null ? '—' : Number(v).toLocaleString('zh-CN')
const percent = (v) => v == null ? '—' : number(v) + '%'
const dateText = (v) => v ? esc(v.replace('T', ' ').slice(0, 16)) : '—'
const projectLink = (p) => can('projects', p.project_id)
  ? `<a class="projectLink" href="#project/${path(p.project_id)}">${esc(projectName(p))}</a>` : esc(projectName(p))
const regionName = (r) => `${r.city} · ${r.district}`
const regionKey = (r) => JSON.stringify([r.city, r.district])
const heading = (title, detail = '') => `<div class="ov-panel-head"><h2>${esc(title)}</h2>${detail}</div>`
const panel = (title, content, detail = '', cls = '') => `<section class="ov-panel ${cls}">${heading(title, detail)}${content}</section>`
const noData = (text = '当前范围暂无数据') => `<p class="ov-no-data">${esc(text)}</p>`
const legend = (series) => `<div class="ov-legend">${series.map((s, i) => `<span class="ov-series-${i}">${esc(s.name)}</span>`).join('')}</div>`

function metrics(items) {
  return `<dl class="ov-metrics">${items.map(([name, value, unit, detail, tone = '']) => `<div class="${tone}"><dt>${esc(name)}</dt><dd>${esc(value)}${unit ? `<small>${esc(unit)}</small>` : ''}</dd><p>${esc(detail)}</p></div>`).join('')}</dl>`
}

function trendChart(data) {
  const rows = data.trend
  if (!rows.length || !rows.some((r) => r.discovered || r.completed)) return noData('所选时段暂无隐患发现或销项记录')
  const series = [{ key: 'discovered', name: '发现隐患' }, { key: 'completed', name: '完成销项' }]
  const w = 720, h = 245, left = 48, right = 18, top = 20, bottom = 38
  const max = Math.max(1, ...rows.flatMap((r) => series.map((s) => r[s.key])))
  const ceiling = Math.max(4, Math.ceil(max / 4) * 4)
  const x = (i) => left + (rows.length === 1 ? (w - left - right) / 2 : i * (w - left - right) / (rows.length - 1))
  const y = (v) => h - bottom - v / ceiling * (h - bottom - top)
  const ticks = Array.from({ length: 5 }, (_, i) => ceiling * i / 4)
  const interval = Math.max(1, Math.ceil(rows.length / 6))
  return `<figure class="ov-chart">${legend(series)}<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(periods[data.period])}隐患发现与销项趋势">${ticks.map((v) => `<line class="ov-gridline" x1="${left}" x2="${w - right}" y1="${y(v)}" y2="${y(v)}"/><text x="${left - 9}" y="${y(v) + 4}" text-anchor="end">${number(v)}</text>`).join('')}${series.map((s, si) => `<polyline class="ov-line ov-stroke-${si}" points="${rows.map((r, i) => `${x(i)},${y(r[s.key])}`).join(' ')}"/>${rows.map((r, i) => `<circle class="ov-dot ov-fill-${si}" cx="${x(i)}" cy="${y(r[s.key])}" r="3"><title>${esc(r.label)} ${s.name} ${r[s.key]} 条</title></circle>`).join('')}`).join('')}${rows.map((r, i) => i % interval === 0 || i === rows.length - 1 ? `<text x="${x(i)}" y="${h - 10}" text-anchor="middle">${esc(r.label.slice(5))}</text>` : '').join('')}</svg><figcaption>发现按报告完成时间；销项按实际完成时间，可包含此前发现的隐患。</figcaption><details><summary>查看趋势明细</summary>${table(['日期', '发现隐患', '完成销项'], rows.map((r) => [esc(r.label), number(r.discovered), number(r.completed)]))}</details></figure>`
}

function regionBars(data, mode) {
  const rows = data.districts
  if (!rows.length) return noData()
  const series = mode === 'risks' ? [{ key: 'hazards', name: '发现隐患' }, { key: 'completed', name: '已销项' }]
    : mode === 'devices' ? [{ key: 'online', name: '登记在线' }, { key: 'offline', name: '登记离线 / 异常' }]
      : [{ key: 'active', name: '在建项目' }, { key: 'risk_projects', name: '未销项隐患项目' }]
  const max = Math.max(1, ...rows.flatMap((r) => series.map((s) => r[s.key])))
  return `<figure class="ov-chart">${legend(series)}<div class="ov-region-chart">${rows.map((r) => `<div class="ov-bar-row"><span>${esc(r.district)}<small>${esc(r.city)}</small></span><div>${series.map((s, si) => `<div class="ov-bar-pair"><meter class="ov-meter-${si}" min="0" max="${max}" value="${r[s.key]}" aria-label="${esc(regionName(r))} ${s.name}">${number(r[s.key])}</meter><b>${number(r[s.key])}</b></div>`).join('')}</div></div>`).join('')}</div><figcaption>按市与区县组合统计；下方表格保留完整地区和数值。</figcaption></figure>`
}

function distribution(data, current) {
  if (!data.districts.length) return noData('尚未登记项目归属')
  const list = `<div class="ov-distribution">${data.districts.map((r) => `<button type="button" class="ov-region" data-region="${esc(regionKey(r))}"${current === r ? ' aria-current="true"' : ''}><span>${esc(r.district)}<small>${esc(r.city)}</small></span><strong>${number(r.active)}<small>在建</small></strong><span class="${r.pending ? 'ov-warning' : ''}">${number(r.risk_projects)}<small>隐患项目</small></span></button>`).join('')}</div>`
  return current ? list : list + '<p class="ov-caption">选择区县查看对应项目。项目档案尚无坐标，按登记归属展示。</p>'
}

function districtDetail(row) {
  return `<span class="ov-place"><strong>${esc(row.district)}${icon('chevron-right', 17)}</strong><small>${esc(row.city)}</small></span>
    <span class="ov-local-stats">
      <span>未销项<b class="${row.pending ? 'ov-warning' : ''}">${number(row.pending)}<small>条</small></b></span>
      <span>逾期未销项<b class="${row.overdue ? 'ov-danger' : ''}">${number(row.overdue)}<small>条</small></b></span>
      <span>销项率<b>${percent(row.completion_rate)}</b></span>
    </span>`
}

function districtTour(data, key) {
  const rows = data.districts
  if (!rows.length) return noData('尚未登记项目归属')
  const index = Math.max(0, rows.findIndex(r => regionKey(r) === key))
  const row = rows[index]
  return `<div class="ov-tour" role="group" aria-label="区县概况">
    <button type="button" class="ov-spot" data-region="${esc(regionKey(row))}" title="查看区县项目">${districtDetail(row)}</button>
    ${rows.length > 1 ? `<div class="ov-steps">
      <button type="button" data-step="-1" aria-label="上一个区县">${icon('chevron-left')}</button>
      <span><b>${index + 1}</b> / ${rows.length}</span>
      <button type="button" data-step="1" aria-label="下一个区县">${icon('chevron-right')}</button>
    </div>` : ''}
  </div>${distribution(data, row)}`
}

// Only move the district list, never the workbench or the user's focused row.
function revealDistrict(content) {
  const current = $('.ov-region[aria-current]', content)
  if (!current) return
  const list = current.parentElement
  if (list.matches(':hover, :focus-within') || list.scrollHeight <= list.clientHeight) return
  const row = current.getBoundingClientRect(), box = list.getBoundingClientRect()
  if (row.top < box.top || row.bottom > box.bottom) {
    list.scrollTop += row.top - box.top - (box.height - row.height) / 2
  }
}

function statusDistribution(data) {
  const total = data.summary.projects
  if (!total) return noData('暂无项目档案')
  const statuses = Object.entries(data.statuses)
  const circumference = 2 * Math.PI * 64
  let offset = 0
  return `<div class="ov-status"><svg viewBox="0 0 180 180" role="img" aria-label="项目状态分布，共 ${total} 个项目">${statuses.map(([name, n], i) => {
    const length = n / total * circumference
    const result = `<circle class="ov-ring ov-status-${i}" cx="90" cy="90" r="64" stroke-dasharray="${length} ${circumference - length}" stroke-dashoffset="${-offset}" transform="rotate(-90 90 90)"><title>${esc(name)} ${n} 个</title></circle>`
    offset += length
    return result
  }).join('')}<text x="90" y="88" text-anchor="middle" class="ov-ring-number">${number(total)}</text><text x="90" y="111" text-anchor="middle">项目总数</text></svg><dl>${statuses.map(([name, n], i) => `<div><dt class="ov-status-label-${i}">${esc(name)}</dt><dd>${number(n)}</dd></div>`).join('')}</dl></div>`
}

function districtTable(data, mode) {
  let cols, values
  if (mode === 'devices') {
    cols = ['市 / 区县', '设备总数', '登记在线', '离线 / 异常', '未登记状态', '在线率']
    values = (r) => [number(r.devices), number(r.online), number(r.offline), number(r.unknown), percent(r.online_rate)]
  } else {
    cols = ['市 / 区县', '在建项目', '隐患项目', '安责险覆盖率', '发现隐患', '已销项', '销项率']
    values = (r) => [number(r.active), number(r.risk_projects), percent(r.insurance_rate), number(r.hazards), number(r.completed), percent(r.completion_rate)]
  }
  return table(cols, data.districts.map((r) => [`<button type="button" class="link" data-region="${esc(JSON.stringify([r.city, r.district]))}">${esc(regionName(r))}</button>`, ...values(r)]))
}

function projectRanks(data, limit = 10) {
  const rows = data.projects.filter((p) => p.hazards).slice(0, limit)
  return table(['项目名称', '所属地区', '去重事件', '观测命中', '整改口径隐患', '待派单', '未销项', '已销项', '逾期', '销项率'], rows.map((p) => [
    projectLink(p), esc(regionName(p)), number(p.events ?? p.hazards), number(p.observations ?? p.hazards), number(p.hazards), number(p.unassigned), number(p.pending), number(p.completed),
    `<span class="${p.overdue ? 'ov-danger' : ''}">${number(p.overdue)}</span>`, percent(p.completion_rate),
  ]), '当前范围暂无隐患记录')
}

function orderTable(data, compact = false) {
  if (compact) return table(['工单 / 项目', '隐患 / 已销项', '逾期'], data.orders.map(o => [
    `<div class="ov-order"><strong>工单 #${o.order_id}</strong><div>${projectLink(o)}</div><small>截止 ${dateText(o.deadline)}</small>${can('flows') ? `<a href="#flow/${path(o.list_id)}" title="${esc(o.task_id)}">查看批次与流程</a>` : ''}</div>`,
    `${number(o.hazards)} / ${number(o.completed)}`,
    `<span class="${o.overdue ? 'ov-danger' : ''}">${number(o.overdue)}</span>`,
  ]), '暂无可查看的整改工单')
  return table(['工单 / 项目', '所属批次', '隐患数', '已销项', '逾期', '截止时间'], data.orders.map((o) => [
    `<strong>工单 #${o.order_id}</strong><div>${projectLink(o)}</div>`,
    can('flows') ? `<a href="#flow/${path(o.list_id)}">${esc(o.task_id)}</a>` : esc(o.task_id),
    number(o.hazards), number(o.completed), number(o.overdue), dateText(o.deadline),
  ]), '暂无可查看的整改工单')
}

function deviceAlerts(data) {
  return table(['设备编号 / 位置', '项目名称', '所属地区', '登记状态', '操作'], data.device_alerts.map((d) => [
    `<strong>${esc(d.equipment_id)}</strong><div class="muted">${esc(d.position || '位置未登记')}</div>`,
    projectLink(d), esc(regionName(d)), `<span class="${d.state === 2 ? 'ov-danger' : 'ov-warning'}">${d.state === 2 ? '离线 / 异常' : '状态未登记'}</span>`,
    monitorLink(d.project_id, d.equipment_id) || (can('projects', d.project_id) ? `<a href="#project/${path(d.project_id)}">查看设备</a>` : '—'),
  ]), data.summary.devices ? '暂无离线、异常或状态缺失设备' : '当前范围暂无设备')
}

function inspectionStats(data) {
  const modes = { random: 'AI 抽检', network: '网络巡检', project: '主动巡检 · 项目', equipment: '主动巡检 · 设备' }
  return table(['巡检方式', '项目巡检次数', '成功 / 部分成功', '执行中', '失败'], data.inspections.map((r) => [
    esc(modes[r.mode] || r.mode), number(r.inspections), number(r.successful), number(r.running), number(r.failed),
  ]), '所选时段尚未发起巡检')
}

function safety(data) {
  const s = data.summary
  return metrics([
    ['在建项目', number(s.active), '个', `全部项目 ${number(s.projects)} 个`],
    ['未销项隐患项目占比', percent(s.risk_rate), '', `${number(s.risk_projects)} 个项目存在未销项隐患`, 'ov-warning'],
    ['在建安责险覆盖率', percent(s.insurance_rate), '', `已登记投保 ${number(s.insured)} 个 · 未登记 ${number(s.insurance_unknown)} 个`, 'ov-success'],
  ]) + `<div class="ov-two">${panel('隐患发现与销项趋势', trendChart(data))}${panel('项目区域分布', distribution(data))}</div>`
    + panel('各区县安全统计', districtTable(data, 'safety'), exportButton('safety'))
    + `<div class="ov-two">${panel('项目状态分布', statusDistribution(data))}${panel('巡检执行概况', inspectionStats(data))}</div>`
}

function risks(data) {
  const s = data.summary
  return metrics([
    ['去重隐患事件', number(s.events ?? s.hazards), '条', `观测命中 ${number(s.observations ?? s.hazards)} 次 · 整改口径 ${number(s.hazards)} 条`],
    ['未销项隐患', number(s.pending), '条', '含待派单、整改中、待复核和待审核', 'ov-warning'],
    ['已完成销项', number(s.completed), '条', `当前销项率 ${percent(s.completion_rate)}`, 'ov-success'],
    ['逾期未销项', number(s.overdue), '条', '已派单且超过整改截止时间', 'ov-danger'],
    ['平均整改耗时', number(s.average_days), '天', '本期发现且已销项隐患，从派单到销项'],
  ]) + `<div class="ov-two">${panel('各区县隐患统计', regionBars(data, 'risks'))}${panel('隐患发现与销项趋势', trendChart(data))}</div>`
    + panel('项目隐患排名 · 前 10', projectRanks(data), exportButton('risks'))
    + panel('整改工单跟踪 · 前 10', orderTable(data), '<span class="ov-caption">按工单编号独立统计</span>')
}

function devices(data) {
  const s = data.summary
  return metrics([
    ['监控设备总数', number(s.devices), '台', '按项目编号与设备编号去重'],
    ['登记在线设备', number(s.online), '台', `登记在线率 ${percent(s.online_rate)}`, 'ov-success'],
    ['登记离线 / 异常', number(s.offline), '台', `另有 ${number(s.unknown)} 台未登记状态`, 'ov-danger'],
  ]) + `<div class="ov-two">${panel('各区县设备状态', regionBars(data, 'devices'))}${panel('设备状态说明', `<div class="ov-device-state">${icon('monitor-check', 44)}<h3>当前设备档案快照</h3><p>在线与离线来自设备档案中的登记状态。尚未接入实时心跳、状态历史与异常处置流程。</p><p>统计时段影响巡检和隐患数据，设备数量与状态始终为当前快照。</p></div>`)}</div>`
    + panel('各区县设备统计', districtTable(data, 'devices'), exportButton('devices'))
    + panel('设备异常与状态缺失 · 前 10', deviceAlerts(data), `<span class="ov-caption">共 ${number(data.device_alert_count)} 台需核查</span>`)
}

function screen(data, currentRegion) {
  const s = data.summary
  return `<div class="ov-screen-title"><h2>${esc(data.scope === 'all' ? '建设工程安全监管总览' : (state.user.org_name || '本单位') + ' · 安全监管总览')}</h2><p>${esc([data.city || '全部市', data.district || '全部区县', periods[data.period]].join(' / '))}</p></div>`
    + metrics([['在建项目', number(s.active), '个', `项目总数 ${number(s.projects)}`], ['发现隐患', number(s.hazards), '条', `未销项 ${number(s.pending)}`, 'ov-warning'], ['完成销项', number(s.completed), '条', `销项率 ${percent(s.completion_rate)}`, 'ov-success'], ['登记在线设备', number(s.online), '台', `在线率 ${percent(s.online_rate)}`]])
    + `<div class="ov-screen-grid">
        ${panel('工程建设分布', regionBars(data, 'safety'))}
        ${panel('监管区域', districtTour(data, currentRegion), '<a href="#overview-safety">全域安全态势</a>', 'ov-regions')}
        ${panel('隐患发现与销项趋势', trendChart(data))}
        ${panel('项目状态分布', statusDistribution(data))}
        ${panel('整改工单跟踪', orderTable(data, true))}
        ${panel('隐患项目排名', table(['项目', '未销项', '逾期'], data.projects.filter((p) => p.pending).slice(0, 5).map((p) => [projectLink(p), number(p.pending), number(p.overdue)])), '<a href="#overview-risks">风险治理</a>')}
        ${panel('各区县安责险', table(['地区', '在建 / 已投保', '覆盖率'], data.districts.map((r) => [esc(regionName(r)), `${number(r.active)} / ${number(r.insured)}`, percent(r.insurance_rate)])))}
        ${panel('智能巡检', inspectionStats(data))}
        ${panel('设备在线概况', metrics([['设备总数', number(s.devices), '台', `离线 / 异常 ${number(s.offline)} · 未登记 ${number(s.unknown)}`]]), '<a href="#overview-devices">设备监管</a>')}
    </div>`
}

// A new timestamp alone should not replace controls or interrupt someone reading the screen.
function updateScreen(content, data, previous) {
  const next = document.createElement('div')
  next.innerHTML = screen(data, $('.ov-spot', content)?.dataset.region)
  const metrics = ['active', 'hazards', 'completed', 'online']
  const selector = ':scope > .ov-metrics > div, .ov-screen-grid .ov-panel'
  const blocks = content.querySelectorAll(selector)
  const changes = []
  content.querySelectorAll('.ov-change').forEach(el => el.remove())
  next.querySelectorAll(selector).forEach((block, i) => {
    const old = blocks[i]
    if ($('details[open]', old) && $('details', block)) $('details', block).open = true
    if (old.isEqualNode(block)) return
    // If only the secondary count/rate changed, leave the headline value unmarked.
    const key = metrics[i]
    const delta = key && data.summary[key] - previous.summary[key]
    const heading = $(key && !delta ? 'p' : 'dt, h2', block)
    const note = delta ? (delta > 0 ? '+' : '') + number(delta) : '已更新'
    changes.push(heading.textContent + ' ' + note)
    heading.insertAdjacentHTML('beforeend', `<span class="ov-change" title="与上次刷新相比">${note}</span>`)
    const focus = old.contains(document.activeElement) ? document.activeElement : null
    const scroll = $('.scroll, .ov-region-chart, .ov-distribution', old)
    const x = scroll?.scrollLeft, y = scroll?.scrollTop
    old.replaceWith(block)
    const target = $('.scroll, .ov-region-chart, .ov-distribution', block)
    if (target && scroll) target.scrollTo(x, y)
    if (focus) {
      const same = [...block.querySelectorAll('a, button, summary')].find(el =>
        el.tagName === focus.tagName && el.className === focus.className && el.href === focus.href &&
        el.dataset.region === focus.dataset.region && el.dataset.step === focus.dataset.step)
      same?.focus({ preventScroll: true })
    }
    if (block.classList.contains('ov-regions')) revealDistrict(content)
  })
  return changes
}

const exportButton = (view) => `<button type="button" data-export="${view}">${icon('download', 17)}导出数据</button>`

export const overview = (mode) => ({ page, active, header }) => {
  if (filterUser !== state.user.id) {
    Object.assign(filters, { city: '', district: '', period: 'year', q: '' })
    filterUser = state.user.id
  }
  header(titles[mode], ['devices', 'screen'].includes(mode) ? monitorLink('', '', '视频监控') : '')
  const live = mode === 'screen'
  let generation = 0, disposed = false, lastData, applied, returnFilters, searchTimer
  const intro = live
    ? `<p>${icon('activity', 18)}<span class="ov-cadence"></span></p>
       <button type="button" data-playback></button>
       <button type="button" data-focus aria-pressed="false">专注模式</button>
       <button type="button" class="ov-filter-toggle" aria-expanded="false" aria-controls="ov-screen-filters">筛选条件</button>`
    : `<p>${mode === 'risks' ? '跟进隐患发现、派单、整改与销项全过程。' : mode === 'devices' ? '查看项目监控设备的登记状态，定位离线与状态缺失设备。' : '从项目分布到隐患治理，查看区域安全监管情况。'}</p><a class="button" href="#overview-screen">打开监管大屏</a>`
  page.innerHTML = `<div class="ov-root ${live ? 'ov-screen' : ''}"><div class="ov-intro">${intro}</div>
    <form class="ov-filters" aria-label="数据总览筛选"><label>市<select name="city"></select></label><label>区县<select name="district"></select></label><label>统计时段<select name="period">${Object.entries(periods).map(([k, v]) => opt(k, v, k === filters.period)).join('')}</select></label><label class="ov-search">项目名称 / 编号<input name="q" type="search" maxlength="255" placeholder="搜索项目名称或编号" value="${esc(filters.q)}"></label></form><div class="ov-update"${live ? '' : ' role="status"'}></div><div class="ov-error" role="alert"></div><div class="ov-content" aria-busy="true"><p class="loading">正在汇总监管数据…</p></div><p class="ov-footnote">项目、设备和安责险为当前档案快照；隐患按所选时段发现、当前状态统计，合并重复项与已删除巡检不计入。设备登记状态不代表实时连接状态。</p></div>`
  const root = $('.ov-root', page), form = $('form', root), content = $('.ov-content', root)
  let paused = false, refreshTimer, rotationTimer
  const motion = matchMedia('(prefers-reduced-motion: reduce)')
  const running = () => live && !disposed && active() && !paused && !returnFilters && !document.hidden
  const canRotate = () => lastData?.districts.length > 1 && !motion.matches

  function showPlayback() {
    if (!live) return
    const button = $('[data-playback]', root)
    button.hidden = Boolean(returnFilters)
    const action = paused ? '继续' : '暂停'
    button.setAttribute('aria-label', action + '自动刷新' + (canRotate() ? '和区县轮播' : ''))
    button.innerHTML = (paused ? icon('play', 16) : '<svg class="icon" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path stroke-width="3" d="M8 5v14M16 5v14"/></svg>') + action
    $('.ov-cadence', root).textContent = returnFilters ? '查看项目列表时暂停自动刷新'
      : paused ? '自动刷新' + (canRotate() ? '和区县轮播' : '') + '已暂停'
        : `每 ${refreshSeconds} 秒刷新` + (canRotate() ? ` · 每 ${rotationSeconds} 秒轮播区县` : '')
  }

  function stepDistrict(step) {
    const spot = $('.ov-spot', content), rows = lastData.districts
    const from = rows.findIndex(r => regionKey(r) === spot.dataset.region)
    const index = (from + step + rows.length) % rows.length
    spot.dataset.region = regionKey(rows[index])
    // Keep the hit area and static labels still. Only new values enter from the chosen direction.
    const next = document.createElement('div')
    next.innerHTML = districtDetail(rows[index])
    const selector = '.ov-place strong, .ov-place small, .ov-local-stats b'
    const values = next.querySelectorAll(selector)
    spot.querySelectorAll(selector).forEach((value, i) => {
      const replacement = values[i]
      if (value.isEqualNode(replacement)) return
      value.replaceWith(replacement)
      if (!motion.matches) replacement.animate(
        [{ transform: `translateX(${step * 8}px)` }, { transform: 'none' }],
        { duration: 240, easing: 'cubic-bezier(.16,1,.3,1)' },
      )
    })
    $('.ov-steps b', content).textContent = index + 1
    $('.ov-region[aria-current]', content)?.removeAttribute('aria-current')
    content.querySelectorAll('.ov-region')[index].setAttribute('aria-current', 'true')
    revealDistrict(content)
  }

  function scheduleRotation() {
    clearTimeout(rotationTimer)
    if (!running() || !canRotate() || content.inert) return
    rotationTimer = setTimeout(() => {
      const tour = $('.ov-tour', content)
      if (!tour || !running()) return
      const rect = tour.getBoundingClientRect()
      const reading = $('.ov-tour:hover, .ov-spot:focus, .ov-steps :focus-visible, .ov-distribution:hover, .ov-distribution:focus-within', content)
      if (rect.top < innerHeight && rect.bottom > 0 && !reading && !$('dialog[open]')) stepDistrict(1)
      scheduleRotation()
    }, rotationSeconds * 1000)
  }

  function scheduleRefresh(immediate = false) {
    clearTimeout(refreshTimer)
    if (!running() || content.inert) return
    refreshTimer = setTimeout(() => {
      if (!running() || content.inert) return
      if ($('dialog[open]')) return scheduleRefresh()
      fetchOverview(++generation, true)
    }, immediate ? 0 : refreshSeconds * 1000)
  }

  function syncPlayback() {
    // Discard an outstanding poll on pause or tab hide. Explicit filters still finish.
    if (!running() && !content.inert) generation++
    showPlayback()
    scheduleRotation()
    scheduleRefresh(true)
  }
  if (live) {
    form.id = 'ov-screen-filters'
    $('.ov-update', root).insertAdjacentHTML('afterend', '<div class="ov-announcement visuallyHidden" role="status"></div>')
    showPlayback()
    document.addEventListener('visibilitychange', syncPlayback)
    motion.addEventListener('change', syncPlayback)
  }
  function setRegions(regions = [filters]) {
    const cities = [...new Set(regions.map((r) => r.city).filter(Boolean))]
    form.elements.city.innerHTML = opt('', '全部市', !filters.city) + cities.map((city) => opt(city, city, city === filters.city)).join('')
    const districts = [...new Set(regions.filter((r) => !filters.city || r.city === filters.city).map((r) => r.district).filter(Boolean))]
    form.elements.district.innerHTML = opt('', '全部区县', !filters.district) + districts.map((d) => opt(d, d, d === filters.district)).join('')
  }
  // Keep the current selection visible until the authorized region list arrives.
  setRegions()
  function load(delay = 0) {
    clearTimeout(searchTimer)
    clearTimeout(refreshTimer)
    clearTimeout(rotationTimer)
    const request = ++generation
    content.setAttribute('aria-busy', 'true')
    content.inert = true
    $('.ov-error', root).textContent = ''
    if (delay) {
      searchTimer = setTimeout(() => fetchOverview(request), delay)
      return
    }
    return fetchOverview(request)
  }
  async function fetchOverview(request, background = false) {
    const selected = { ...filters }
    try {
      const data = await api('/data-overview?' + new URLSearchParams(selected))
      if (disposed || !active() || request !== generation) return
      if (!background || JSON.stringify(lastData?.regions) !== JSON.stringify(data.regions)) setRegions(data.regions)
      if (filters.city !== form.elements.city.value || filters.district !== form.elements.district.value) {
        // An archived region may no longer be available to this account.
        clearResults()
        filters.city = form.elements.city.value
        filters.district = ''
        setRegions(data.regions)
        load()
        return
      }
      const comparable = background && lastData && lastData.scope === data.scope &&
        lastData.start === data.start && JSON.stringify(applied) === JSON.stringify(selected)
      const changes = comparable ? updateScreen(content, data, lastData) : []
      if (!comparable) content.innerHTML = ({ screen, safety, risks, devices }[mode])(data)
      const resetRotation = !comparable || lastData.districts.length !== data.districts.length
      lastData = data
      returnFilters = null
      applied = selected
      $('.ov-error', root).textContent = ''
      const scope = data.scope === 'all' ? '全部项目' : '本单位关联及授权项目'
      const updated = data.generated_at.replace('T', ' ').slice(0, 19)
      $('.ov-update', root).innerHTML = `监管范围：${scope}<span>更新于 ${esc(updated)}（北京时间）</span>`
      if (live) {
        $('.ov-announcement', root).textContent = changes.length ? '与上次刷新相比，' + changes.join('，') : ''
        showPlayback()
        if (background && resetRotation) scheduleRotation()
      }
      return data
    } catch (error) {
      if (disposed || !active() || request !== generation) return
      if (error.status === 403) {
        clearResults()
        setRegions([])
        if (live) paused = true
      }
      const alert = $('.ov-error', root)
      alert.textContent = error.message + (lastData ? ' 当前保留上次成功加载的结果。' : '')
      alert.insertAdjacentHTML('beforeend', ' <button type="button" data-retry>重试</button>')
      if (!lastData) content.innerHTML = empty('暂时无法汇总数据', error.status === 403 ? '请确认当前账号的访问权限。' : '请检查服务后重试。', '', 'circle-alert')
      showPlayback()
    } finally {
      if (!disposed && active() && request === generation) {
        content.setAttribute('aria-busy', 'false')
        content.inert = false
        if (!background) scheduleRotation()
        scheduleRefresh()
      }
    }
  }
  function clearResults() {
    lastData = applied = returnFilters = null
    content.replaceChildren()
    $('.ov-update', root).textContent = ''
    if (live) $('.ov-announcement', root).textContent = ''
  }
  form.onsubmit = (e) => {
    e.preventDefault()
    filters.q = form.elements.q.value
    load()
  }
  form.onchange = ({ target }) => {
    if (target.tagName !== 'SELECT') return
    filters[target.name] = target.value
    if (target === form.elements.city) {
      filters.district = ''
      setRegions(lastData?.regions)
    }
    load()
  }
  const search = form.elements.q
  function filterProjects(event) {
    if (event.isComposing) return clearTimeout(searchTimer)
    filters.q = search.value
    load(filters.q ? 200 : 0)
  }
  search.oninput = filterProjects
  search.addEventListener('compositionend', filterProjects)
  const exitFocus = () => {
    document.body.classList.remove('overview-focus')
    const focus = $('[data-focus]', root)
    if (focus) { focus.textContent = '专注模式'; focus.setAttribute('aria-pressed', 'false') }
  }
  const onKey = (event) => { if (event.key === 'Escape') exitFocus() }
  document.addEventListener('keydown', onKey)
  root.onclick = async (event) => {
    const b = event.target.closest('button')
    if (!b) return
    if (b.hasAttribute('data-playback')) {
      paused = !paused
      syncPlayback()
    } else if (b.dataset.step) {
      stepDistrict(Number(b.dataset.step))
      scheduleRotation()
    } else if (b.classList.contains('ov-filter-toggle')) {
      b.setAttribute('aria-expanded', String(root.classList.toggle('ov-show-filters')))
    } else if (b.hasAttribute('data-focus')) {
      const on = document.body.classList.toggle('overview-focus')
      b.textContent = on ? '退出专注模式' : '专注模式'
      b.setAttribute('aria-pressed', String(on))
    } else if (b.hasAttribute('data-retry')) {
      load()
    } else if (b.dataset.region) {
      const previous = { ...applied }
      Object.assign(filters, previous)
      ;[filters.city, filters.district] = JSON.parse(b.dataset.region)
      form.elements.period.value = filters.period
      form.elements.q.value = filters.q
      setRegions(lastData.regions)
      const data = await load()
      if (active() && !disposed && data) {
        returnFilters = previous
        if (live) syncPlayback()
        $('.ov-content', root).innerHTML = panel(`${filters.city} · ${filters.district} · 项目列表`, table(
          ['项目名称', '项目编号', '状态', '未销项隐患', '设备数'],
          data.projects.map((p) => [projectLink(p), esc(p.project_id), esc(p.project_status), number(p.pending), number(p.devices)]),
        ), '<button type="button" data-return>返回总览</button>')
      }
    } else if (b.hasAttribute('data-return') && returnFilters) {
      Object.assign(filters, returnFilters)
      form.elements.period.value = filters.period
      form.elements.q.value = filters.q
      setRegions(lastData.regions)
      await load()
    } else if (b.dataset.export && applied) {
      b.disabled = true
      try {
        const params = { ...applied, view: b.dataset.export }
        const blob = await api('/data-overview/export?' + new URLSearchParams(params))
        if (disposed || !active()) return
        const url = URL.createObjectURL(blob), a = document.createElement('a')
        a.href = url
        a.download = titles[mode] + '-' + periods[params.period] + '.csv'
        document.body.append(a)
        a.click()
        a.remove()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      } catch (error) { if (!disposed && active()) $('.ov-error', root).textContent = error.message }
      finally { b.disabled = false }
    }
  }
  load()
  return () => {
    disposed = true
    clearTimeout(searchTimer)
    clearTimeout(refreshTimer)
    clearTimeout(rotationTimer)
    document.removeEventListener('visibilitychange', syncPlayback)
    motion.removeEventListener('change', syncPlayback)
    exitFocus()
    document.removeEventListener('keydown', onKey)
  }
}
