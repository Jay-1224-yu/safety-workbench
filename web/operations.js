import { $, api, btn, date, empty, esc, icon, loading, projectName, table, tool } from './base.js'
import { modelName } from './models.js'

const refresh = () => tool('reload', '刷新', 'refresh-cw')
const metric = (title, value, symbol, color = 'blue') =>
  `<div class="metric"><span class="${color}">${icon(symbol, 17)}${title}</span><strong>${value}</strong></div>`

export async function operations({page, active, header}) {
  header('平台运行总览', refresh())
  const data = await api('/operations')
  if (!active()) return
  page.innerHTML = `<section class="panel summary">
    <div class="split wrap"><h2>运行状态</h2><span class="muted">共 ${data.projects} 个项目</span></div>
    <div class="opsMetrics">
      ${metric('已绑定设备', data.devices, 'video')}
      ${metric('离线设备', data.offline, 'circle-alert', data.offline ? 'amber' : 'green')}
      ${metric('执行中任务', data.running, 'activity')}
      ${metric('含失败项 · 近 24 小时', data.failed, 'triangle-alert', data.failed ? 'amber' : 'green')}
    </div></section>
    <div class="split wrap opsBar"><h2>模型执行情况</h2><a class="button link" href="#ops-tasks">查看任务${icon('chevron-right',16)}</a></div>
    <section class="panel">
      ${table(['模型', '任务数', '设备总数', '成功', '失败', '未完成'], data.models.map(m => [
        esc(modelName(m.ai_model)), m.batches, m.total, m.successes, m.failures, m.total - m.successes - m.failures,
      ]), '近 24 小时没有已发起的任务')}
    </section>
    <p class="muted">统计近 24 小时内创建且已发起的任务，按设备计数。设备状态取自档案记录。</p>`
}

function health(text, failure) {
  return `<span class="status ${failure ? 'amber' : ''}">${failure ? icon('circle-alert', 16) : ''}${esc(text)}</span>`
}

function deviceTable(items) {
  return table(['项目名称', '设备编号', '登记状态'], items.map(row => [
    `<div><b>${esc(projectName(row))}</b><small>档案编号 ${esc(row.project_id)}</small></div>`,
    esc(row.equipment_id || '—'), health(row.device_state, row.device_state === '离线'),
  ]), '没有匹配的设备或项目')
}

function jobTable(items) {
  return table(['创建时间', '模型', '任务状态', '设备总数', '成功', '失败'], items.map(row => [
    date(row.created_at), row.status ? esc(modelName(row.ai_model)) : '—',
    health(row.status_name, row.status >= 3), row.total_count, row.success_count, row.fail_count,
  ]), '没有匹配的任务')
}

function monitorList(isDevice) {
  return async ({page, active, header}) => {
    header(isDevice ? '项目与设备' : '巡检任务监控', refresh())
    const choices = isDevice ? {all: '全部项目', offline: '仅离线'} :
      {all: '全部任务', running: '执行中', failed: '含失败项'}
    page.innerHTML = `<div class="split wrap opsBar">
      <div class="seg" role="group" aria-label="状态筛选">${Object.entries(choices).map(([key,label]) =>
        `<button data-filter="${key}" aria-pressed="${key === 'all'}">${label}</button>`).join('')}</div>
      ${isDevice ? `<label class="search">${icon('search')}<input type="search" placeholder="项目名称或设备编号" maxlength="100" aria-label="搜索项目名称或设备编号"></label>` : ''}
      </div>
      <section class="panel" aria-live="polite"></section>
      <div class="row notePager opsPager" hidden>
        <button aria-label="上一页">${icon('chevron-left')}</button><span></span>
        <button aria-label="下一页">${icon('chevron-right')}</button>
      </div>`
    const rows = $('.panel', page), pager = $('.notePager', page), input = $('input', page)
    const [prev, next] = pager.querySelectorAll('button')
    let filter = 'all', current = 1, version = 0, timer
    async function load(number) {
      clearTimeout(timer)
      const request = ++version
      const params = new URLSearchParams({page: number})
      if (isDevice) {
        params.set('q', input.value.trim())
        params.set('offline', filter === 'offline')
      } else params.set('state', filter)
      pager.hidden = true
      rows.innerHTML = loading
      try {
        const data = await api('/operations/' + (isDevice ? 'devices' : 'tasks') + '?' + params)
        if (!active() || request !== version) return
        rows.innerHTML = isDevice ? deviceTable(data.items) : jobTable(data.items)
        current = number
        prev.disabled = current === 1
        next.disabled = !data.has_more
        $('span', pager).textContent = '第 ' + current + ' 页'
        pager.hidden = prev.disabled && next.disabled
      } catch (error) {
        if (active() && request === version)
          rows.innerHTML = empty('无法获取运行状态', error.message, btn('reload', '重新加载', 'refresh-cw'))
      }
    }
    const buttons = page.querySelectorAll('[data-filter]')
    for (const button of buttons) button.onclick = () => {
      filter = button.dataset.filter
      for (const item of buttons) item.setAttribute('aria-pressed', item === button)
      load(1)
    }
    if (input) input.oninput = () => {
      clearTimeout(timer)
      version++
      timer = setTimeout(() => load(1), 250)
    }
    prev.onclick = () => load(current - 1)
    next.onclick = () => load(current + 1)
    load(1)
    return () => clearTimeout(timer)
  }
}

export const devices = monitorList(true)
export const jobs = monitorList(false)
