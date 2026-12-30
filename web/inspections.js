import {
  $,
  actions,
  api,
  area,
  btn,
  busy,
  can,
  date,
  dialog,
  empty,
  esc,
  field,
  go,
  icon,
  info,
  loading,
  message,
  opt,
  path,
  photo,
  projectName,
  projectLabels,
  state,
  staffingNotice,
  watchUpdates,
  reload,
  roles,
  select,
  submit,
  table,
  tool,
} from './base.js'
import { modelField, modelName } from './models.js'
import { detectionControls } from './hazard-learning.js'

const base = '/inspection/tasks'
const modes = { project: '项目巡检', equipment: '指定设备', random: 'AI 抽检', network: '网络巡检' }
const networkFilters = { mode: 'network', state: 'all', days: 0, q: '', page: 1 }
const randomFilters = { mode: 'random', state: 'all', days: 0, q: '', page: 1 }
const filters = { mode: 'active', state: 'all', days: 0, q: '', page: 1 }
const reportFilters = { state: 'done', days: 0, q: '', page: 1 }
const status = (t) => {
  if (t.status === 2 && t.quality_review_count) {
    return `<span class="status amber">${icon('circle-alert', 17)}已完成，画面待复核</span>`
  }
  return `<span class="status ${['muted', 'blue', 'green', 'amber', 'red'][t.status]}">${icon(['clock-3', 'loader-circle', 'circle-check', 'circle-alert', 'circle-x'][t.status], 17)}${esc(t.status_name)}</span>`
}
const image = (task, detail, index) => `${base}/${path(task)}/images/${detail}/${index}`
const download = (id) => btn('downloadReport', '导出 CSV', 'file-down', '', id)
export async function openDraft(...args) {
  const version = state.version
  const drafts = await import('./drafts.js')
  if (version === state.version) return drafts.openDraft(...args)
}
actions.inspectionDraft = () => openDraft('inspection')
actions.reportDraft = id => openDraft('report', id ? { task_id: id } : {}, id ? '批次专报' : '')
actions.downloadReport = async (id) => {
  const blob = await api(`${base}/${path(id)}/rectification-list?format=csv`)
  const a = document.createElement('a')
  const url = URL.createObjectURL(blob)
  a.href = url
  a.download = `巡检隐患-${id}.csv`
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function observeImages(root) {
  const images = new Set()
  let stopped = false
  const observer = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting) continue
      observer.unobserve(target)
      load(target, target.dataset.reportImage, (url) => { target.src = url })
    }
  }, { rootMargin: '120px' })
  async function load(target, path, setSource) {
    try {
      const blob = await api(path)
      if (stopped || !target.isConnected) return
      const url = URL.createObjectURL(blob)
      images.add(url)
      setSource(url)
    } catch {
      if (stopped || !target.isConnected) return
      if (target.tagName === 'IMG') target.dispatchEvent(new Event('error'))
    }
  }
  function openImage(event) {
    const link = event.target.closest('a[data-report-image]')
    if (!link) return
    event.preventDefault()
    const url = link.dataset.reportImage
    api(url).then((blob) => {
      if (stopped || !link.isConnected) return
      const src = URL.createObjectURL(blob)
      const d = dialog(link.getAttribute('aria-label') || link.textContent, `<img class="scene" src="${src}" alt="巡检现场画面">`)
      d.addEventListener('close', () => URL.revokeObjectURL(src), { once: true })
    }).catch((error) => { if (!stopped) message(error.message) })
  }
  root.addEventListener('click', openImage)
  root.querySelectorAll('img[data-report-image]').forEach((img) => observer.observe(img))
  return () => {
    stopped = true
    observer.disconnect()
    root.removeEventListener('click', openImage)
    images.forEach((url) => URL.revokeObjectURL(url))
  }
}
const count = (n) => Number(n).toLocaleString('zh-CN')
function locationText(locations = []) {
  return [...new Set(locations.map((p) => [p.city, p.district].filter(Boolean).join(' · ')).filter(Boolean))].join('、')
}
function safetyStaff(label, staff) {
  if (!staff?.length) return ''
  return `<small><span class="muted">${label}</span>${staff.map(({ real_name, org_name, role_code }) =>
    `<span class="reportSafetyPerson"><strong>${esc(real_name)}</strong> · ${esc(org_name || '单位未登记')} · ${esc(roles[role_code])}</span>`,
  ).join('')}</small>`
}
function rectificationStatus(r, taskId) {
  if (!r) return ''
  const reviewer = r.route === 'construction' ? '建工单位负责人' : '监理单位负责人'
  const labels = {
    missing: '待生成清单', done: '整改完成', handoff: '待监理单位负责人交接',
    claim: '待建工单位安全员领取', dispatch: '待派单', working: '整改处理中',
    review: r.route ? '待' + reviewer + '审核' : '待人工审核',
  }
  const links = {
    handoff: ['list', r.list_id, '交接清单'],
    claim: ['list', r.list_id, '领取整改'],
    dispatch: ['list', r.list_id, '派发整改'],
    view: ['list', r.list_id, '查看清单'],
    work: ['batch-orders', taskId, '处理整改'],
    review: ['batch-reviews', taskId, '审核整改'],
  }
  const entries = r.actions.map((action) => {
    if (action === 'generate') return btn('generate', '补生成清单', 'list-checks', 'link', taskId)
    const [view, id, label] = links[action]
    return `<a class="link" href="#${view}/${path(id)}">${label}${icon('chevron-right', 14)}</a>`
  }).join('')
  const status = r.state === 'missing' ? labels.missing
    : `清单已生成 · ${labels[r.state]}`
  const assigned = safetyStaff('整改负责人', r.assigned_safety_staff)
  const eligible = r.eligible_safety_staff?.length
    ? safetyStaff('可领取', r.eligible_safety_staff)
    : r.eligible_safety_staff ? '<small class="amber">项目尚未配置可领取的安全员</small>' : ''
  const flow = r.flow_id ? `<a class="link" href="#flow/${path(r.flow_id)}">查看整改流程${icon('chevron-right', 14)}</a>` : ''
  return `<div class="reportRectification"><small class="muted">${status}</small>${assigned}${eligible}${flow}${entries}</div>`
}
function overview(o) {
  const done = o.success + o.failed
  const percent = o.devices ? Math.floor((done * 100) / o.devices) : 0
  const metric = (symbol, title, n, unit, color) =>
    `<div class="metric"><span class="${color}">${icon(symbol, 20)}${title}</span><strong>${count(n)}</strong> ${unit}</div>`
  return `<div class="completion"><div class="ring">
  <svg viewBox="0 0 100 100" aria-hidden="true"><circle cx="50" cy="50" r="44"/><circle cx="50" cy="50" r="44" pathLength="100" stroke-dasharray="${percent} 100"/></svg>
  <b>${o.devices ? percent + '%' : '—'}</b></div><div>设备完成率<small>已完成 ${count(done)} / ${count(o.devices)} 台次</small></div></div>
  ${metric('clipboard-check', '巡检任务', o.tasks, '批', 'blue')}${metric('cctv', '巡检成功', o.success, '台次', 'green')}${metric('triangle-alert', '发现隐患', o.hazards, '条', 'amber')}`
}
function taskProjectsLabel(t, showArea = false) {
  const labels = projectLabels(t.projects?.length ? t.projects : t.locations || [], showArea)
  if (!labels.size) return projectName(t)
  const names = [...labels.values()].join('、')
  return labels.size > 1 ? `${labels.size} 个项目 · ${names}` : names
}
function taskRow(t, reporting = false) {
  const target = (t.inspection_mode === 'network' ? '#network-task/' : '#task/') + path(t.task_id)
  const cover = t.cover_id
    ? `<img class="scene" data-report-image="${image(t.task_id, t.cover_id, 0)}" alt="">`
    : icon('scan-line', 28)
  const projectsLabel = taskProjectsLabel(t)
  const name =
    t.inspection_mode === 'equipment'
      ? t.devices.join('、') + (t.total_count > 3 ? ' 等' : '')
      : projectsLabel
  const done = t.success_count + t.fail_count
  const projects = t.rectification || []
  const workflow = projects.length > 1
    ? `<div class="reportRectification"><a class="link" href="${target}">查看各项目整改${icon('chevron-right', 14)}</a></div>`
    : rectificationStatus(projects[0], t.task_id)
  return [
    `<div class="row">${t.can_delete ? `<input type="checkbox" data-pick-inspection="${esc(t.task_id)}" aria-label="选择巡检 ${esc(t.task_id.slice(0, 8))}">` : ''}<a class="subject" href="${target}"><span class="cover">${cover}</span><span><b>${esc(name || modes[t.inspection_mode])}</b>${t.inspection_mode === 'equipment' ? `<small>${esc(projectsLabel)}</small>` : ''}<small>${modes[t.inspection_mode]} · ${esc(t.task_id.slice(0, 8))}</small><small>${esc(locationText(t.locations) || '市区未登记')}</small>${t.ai_model ? `<small>${esc(modelName(t.ai_model))}</small>` : ''}</span></a></div>`,
    date(t.created_at),
    status(t),
    `<div class="progress"><progress max="${t.total_count}" value="${done}" aria-label="设备进度"></progress>${done}/${t.total_count}</div>`,
    t.success_count ? `<span class="reportHazardCount ${t.hazard_count ? 'amber' : ''}">${t.hazard_count} 条</span>${t.quality_review_count ? '<small class="amber">有画面质量问题，待复核</small>' : ''}${workflow}` : '—',
    t.status === 0 && can('inspect')
      ? btn('start', '发起巡检', 'play', 'link', t.task_id)
      : `<div class="row wrap"><a class="link" href="${target}">${t.status === 2 || t.status === 3 ? '查看报告' : '查看详情'}${icon('chevron-right', 16)}</a>${reporting && t.success_count ? download(t.task_id) : ''}</div>`,
  ]
}
export async function tasks({ page, active, header }) {
  return taskIndex({ page, active, header }, false)
}
export async function random(context) {
  return taskIndex(context, false, true)
}
const schedules = '/inspection/schedules'

export async function network({ page, active, header }) {
  header('网络巡检', tool('reload', '刷新网络巡检', 'refresh-cw'))
  page.innerHTML = `<section aria-label="定时计划" id="network-plans">${loading}</section><section aria-label="执行批次" id="network-batches"></section>`
  const batches = $('#network-batches', page)
  const stopBatches = await taskIndex({ page: batches, active, header: () => {} }, false, false, true)
  if (!active()) return stopBatches
  const plans = $('#network-plans', page)
  let stopPlans
  try {
    const [projects, rows] = await Promise.all([api(schedules + '/projects'), api(schedules)])
    if (!active()) return stopBatches
    const eligible = projects.filter((p) => p.camera_count > 0)
    const labels = projectLabels(eligible)
    header('网络巡检', tool('reload', '刷新网络巡检', 'refresh-cw') +
      (eligible.length ? btn('newNetworkPlan', '新建计划', 'plus', 'primary') : ''))
    plans.innerHTML = `<div class="split wrap"><h2>定时计划</h2><span class="muted">北京时间</span></div>
      <form hidden id="network-plan-form" class="panel padded">
        <h3>新建计划</h3>
        ${field('计划名称', 'name', '', 'required maxlength="120"')}
        ${select('执行频率', 'frequency', opt('once', '单次执行') + opt('daily', '每天重复'))}
        <div id="network-time"></div>
        <div id="network-model"></div>
        <h3>巡检项目</h3><div class="options" role="group" aria-label="巡检项目">${eligible.map((p) =>
          `<label class="check"><input type="checkbox" name="project" value="${esc(p.project_id)}">${esc(labels.get(p.project_id))}<span>${p.camera_count} 个摄像头</span></label>`,
        ).join('')}</div>
        <div data-plan-warnings aria-live="polite"></div>
        <p class="note">到达执行时间后，系统自动从所选项目的摄像头抓帧并分析。离线点位会记入报告。</p>
        <div class="row">${submit('保存并启用')}${btn('closeNetworkPlan', '取消')}</div>
      </form>
      <div data-plans></div><small class="muted" role="status" data-plan-status></small>`
    const byId = new Map(projects.map(p => [p.project_id, p]))
    const list = $('[data-plans]', plans)
    const notice = $('[data-plan-status]', plans)
    const planTable = rows => `<div class="panel">${rows.length ? table(['计划', '执行频率', '下次执行', '最近结果', '操作'], rows.map((row) => {
        const finished = row.frequency === 'once' && row.last_run_at
        const canResume = row.frequency === 'daily' || (!finished && Date.parse(row.next_run_at) > Date.now())
        const statusName = ['等待执行', '执行中', '全部成功', '部分成功', '全部失败'][row.last_status]
        const result = row.last_task_id
          ? `<a href="#network-task/${path(row.last_task_id)}">${esc(statusName || '查看批次')}</a>`
          : row.last_error ? '未生成批次' : '—'
        return [
          `<div class="planIdentity"><b>${esc(row.name)}</b><small>${esc(taskProjectsLabel({ projects: row.projects || row.project_ids.map(id => byId.get(id) || { project_id: id }) }, true))}</small>
           <small>${row.ai_model ? esc(modelName(row.ai_model)) : '执行时使用系统默认模型'}</small></div>`,
          row.frequency === 'daily' ? `每天 ${esc(row.next_run_at.slice(11, 16))}` : '单次执行',
          row.enabled ? date(row.next_run_at) : finished ? '已执行' : '已暂停',
          result + (row.last_run_at ? `<br><small>${date(row.last_run_at)}</small>` : '') +
            (row.last_error ? `<br><small>${esc(row.last_error)}</small>` : ''),
          row.enabled || canResume ? btn('toggleNetworkPlan', row.enabled ? '暂停' : '恢复', '', 'link', `${row.id}/${row.enabled ? 'pause' : 'resume'}`) : '—',
        ]
      })) : empty('暂无定时计划', eligible.length ? '可以按日期预约一次巡检，或在每天固定时间自动巡检。' :
        '暂无绑定 RTSP 摄像头的项目。可以先查看一次模拟巡检。',
        '<a class="button" href="#network-demo">查看模拟巡检</a>', 'calendar-days')}</div>`
    let current = rows
    list.innerHTML = planTable(current)
    const delay = () => current.some(row => row.last_status === 1 ||
      (row.enabled && Date.parse(row.next_run_at) <= Date.now() + 15000)) ? 2500 : 15000
    stopPlans = watchUpdates(active, delay, async available => {
      const next = await api(schedules)
      if (!available()) return
      notice.textContent = ''
      if (JSON.stringify(next) === JSON.stringify(current)) return
      current = next
      const focused = document.activeElement
      const value = list.contains(focused) && focused.dataset.value
      list.innerHTML = planTable(current)
      if (value) {
        const replacement = [...list.querySelectorAll('[data-value]')].find(btn => btn.dataset.value === value)
        ;(replacement || $('#head [data-action=reload]'))?.focus({ preventScroll: true })
      }
    }, () => { notice.textContent = '计划更新失败，已保留上次结果，稍后自动重试。' })
    const form = $('#network-plan-form', plans)
    form.addEventListener('change', event => {
      if (event.target.name !== 'project') return
      const chosen = new Set(new FormData(form).getAll('project'))
      $('[data-plan-warnings]', form).innerHTML = staffingNotice(eligible.filter(p => chosen.has(p.project_id)))
    })
    const frequency = $('[name=frequency]', form)
    const renderTime = () => {
      $('#network-time', form).innerHTML = frequency.value === 'daily'
        ? field('每日执行时间', 'daily_at', '', 'required', 'time')
        : field('执行日期和时间', 'run_at', '', 'required', 'datetime-local')
    }
    frequency.onchange = renderTime
    renderTime()
    form.onsubmit = (event) => {
      event.preventDefault()
      busy(event.submitter, async () => {
        const data = new FormData(form)
        const project_ids = data.getAll('project')
        if (!project_ids.length) throw Error('请至少选择一个巡检项目。')
        const payload = { name: data.get('name'), frequency: frequency.value, project_ids }
        payload.model = data.get('model') === 'default' ? null : data.get('model')
        if (frequency.value === 'daily') payload.daily_at = data.get('daily_at')
        else payload.run_at = data.get('run_at') + ':00+08:00'
        await api(schedules, payload)
        reload()
      })
    }
  } catch (error) {
    if (active()) plans.innerHTML = `<div class="panel">${empty('无法读取定时计划', error.message, btn('reload', '重试'), 'circle-alert')}</div>`
  }
  return () => {
    stopPlans?.()
    stopBatches?.()
  }
}

export function networkDemo({ page, header }) {
  header('网络巡检演示', '<a class="button" href="#network">返回真实计划</a>')
  page.innerHTML = `<p class="muted">本页使用模拟数据，仅在当前页面演示抓帧、分析和报告。</p>
    <section aria-labelledby="demo-plan-heading">
      <h2 id="demo-plan-heading">模拟计划</h2>
      <div class="panel padded">
        <div class="split wrap"><h3>示例项目 · 晨间巡检</h3><button id="run-network-demo" type="button" class="primary">${icon('play', 17)}<span>模拟到点执行</span></button></div>
        ${info({ 项目: '滨河安置房（示例）', 执行频率: '每天 08:30（北京时间）', 巡检点位: '3 个模拟摄像头' })}
        <p id="network-demo-status" class="status muted" role="status">${icon('clock-3', 17)}等待计划时间</p>
      </div>
    </section>
    <section class="records" aria-labelledby="demo-results-heading">
      <h2 id="demo-results-heading">模拟执行结果</h2>
      <div id="network-demo-results" class="panel">${empty('尚未执行模拟巡检', '点击“模拟到点执行”，查看抓帧、分析和离线处理结果。', '', 'cctv')}</div>
    </section>`

  const run = $('#run-network-demo', page)
  const label = $('span', run)
  const phase = $('#network-demo-status', page)
  const results = $('#network-demo-results', page)
  let timer

  function updatePhase(text, color, symbol) {
    phase.className = 'status ' + color
    phase.innerHTML = icon(symbol, 17) + esc(text)
  }

  run.onclick = () => {
    if (run.getAttribute('aria-disabled') === 'true') return
    run.setAttribute('aria-disabled', 'true')
    label.textContent = '模拟执行中'
    results.innerHTML = '<p class="loading" role="status">正在生成模拟巡检报告…</p>'
    updatePhase('08:30 已触发，正在采集画面', 'blue', 'loader-circle')
    timer = setTimeout(() => {
      updatePhase('已抓取 2 张画面，正在模拟 AI 分析', 'blue', 'loader-circle')
      timer = setTimeout(() => {
        results.innerHTML = table(['模拟摄像头', '抓帧结果', '示例分析结果'], [
          ['现场主入口', '<span class="status green">' + icon('circle-check', 17) + '抓帧成功</span>', '未发现明显隐患'],
          ['二层作业面', '<span class="status green">' + icon('circle-check', 17) + '抓帧成功</span>', '临边防护栏缺失，待现场核实'],
          ['材料堆放区', '<span class="status amber">' + icon('circle-alert', 17) + '离线已跳过</span>', '未采集到画面'],
        ])
        updatePhase('模拟完成 · 成功 2 个 · 离线 1 个 · 发现 1 条示例隐患', 'amber', 'circle-alert')
        run.removeAttribute('aria-disabled')
        label.textContent = '再次模拟'
      }, 800)
    }, 700)
  }
  return () => clearTimeout(timer)
}

actions.newNetworkPlan = async () => {
  const form = $('#network-plan-form')
  if (form.hidden) {
    const field = await modelField({ schedule: true })
    if (!field) return
    $('#network-model', form).innerHTML = field
  }
  form.hidden = false
  $('[name=name]', form).focus()
}
actions.closeNetworkPlan = () => {
  $('#network-plan-form').hidden = true
  $('[data-action=newNetworkPlan]')?.focus()
}
actions.toggleNetworkPlan = async (value) => {
  const [id, action] = value.split('/')
  await api(schedules + '/' + path(id), { enabled: action === 'resume' }, 'PATCH')
  reload()
}

export async function reports({ page, active, header }) {
  return taskIndex({ page, active, header }, true)
}
async function taskIndex({ page, active, header }, reporting, sampling = false, scheduled = false) {
  const criteria = scheduled ? networkFilters : reporting ? reportFilters : sampling ? randomFilters : filters
  const create = !reporting && !scheduled && can('inspect')
  header(
    reporting ? '巡检报表' : sampling ? 'AI 抽检' : '主动巡检',
    tool('reload', reporting ? '刷新报表' : '刷新任务', 'refresh-cw') +
      (reporting ? btn('reportDraft', '生成报告', 'file-text', 'primary') : '') +
      (sampling && can('random') ? btn('inspectionDraft', '巡检编排', 'list-checks') : '') +
      (create ? btn(sampling ? 'createRandom' : 'create', sampling ? '新建抽检' : '新建巡检', 'plus', 'primary') : ''),
  )
  const period = `<label class="period">${icon('calendar-days', 16)}<select id="days" aria-label="按创建时间筛选">${[0, 7, 30, 90].map((d) => opt(d, d ? '近 ' + d + ' 天' : '全部时间', d === criteria.days)).join('')}</select>${icon('chevron-down', 15)}</label>`
  page.innerHTML = `${reporting || scheduled ? '' : `<section class="panel summary"><div class="split"><h2>巡检概览</h2>${period}</div><div id="stats">${loading}</div></section>`}
    <div class="split records wrap"><h2>${scheduled ? '执行批次' : reporting ? '已结束的巡检批次' : '任务记录'}</h2><div class="row wrap">${reporting || scheduled ? period : ''}<label class="search">${icon('search', 17)}<input type="search" aria-label="搜索批次、项目或设备" id="search" maxlength="255" value="${esc(criteria.q)}" placeholder="搜索批次、项目或设备"></label></div></div>
    ${reporting ? '' : `<div class="seg" id="filters">${Object.entries({
      all: '全部',
      waiting: '待发起',
      running: '执行中',
      done: '已结束',
      failed: '有失败',
    })
      .map(([v, k]) => `<button data-filter="${v}" aria-pressed="${criteria.state === v}">${k}</button>`)
      .join('')}</div>`}
    <div data-inspection-delete hidden class="split wrap rectBatchBar sectionTitle">
      <div class="row wrap"><button type="button" data-select-inspections>全选可删除巡检</button><button type="button" class="link" data-clear-inspections>取消选择</button></div>
      <div class="row wrap"><small data-inspection-count role="status"></small><button type="button" class="danger" data-delete-inspections>删除所选</button></div>
    </div>
    <section class="panel taskTable${reporting ? ' reportTable' : ''}" id="results">${loading}</section><div id="pager" class="split"></div>`
  const selected = new Map()
  const deleteBar = $('[data-inspection-delete]', page)
  const deleteButton = $('[data-delete-inspections]', page)
  const clearSelection = $('[data-clear-inspections]', page)
  let currentItems = []
  function syncSelection() {
    page.querySelectorAll('[data-pick-inspection]').forEach((input) => {
      input.checked = selected.has(input.dataset.pickInspection)
    })
    $('[data-inspection-count]', page).textContent = `已选 ${selected.size} 条`
    deleteButton.disabled = clearSelection.disabled = !selected.size
  }
  $('#results', page).addEventListener('change', (event) => {
    const id = event.target.dataset.pickInspection
    if (!id) return
    if (event.target.checked) selected.set(id, currentItems.find((row) => row.task_id === id))
    else selected.delete(id)
    syncSelection()
  })
  clearSelection.onclick = () => { selected.clear(); syncSelection() }
  $('[data-select-inspections]', page).onclick = (event) => busy(event.currentTarget, async () => {
    const data = await api(base + '?' + new URLSearchParams({ ...criteria, deletable: true }))
    if (!active()) return
    selected.clear()
    data.items.forEach((row) => selected.set(row.task_id, row))
    syncSelection()
  })
  deleteButton.onclick = () => {
    const rows = [...selected.values()]
    dialog('删除巡检批次',
      `<p class="wide">将删除 ${rows.length} 条巡检批次及关联的整改流程，关闭相关待办。历史记录和证据会保留。</p>
      <ul class="wide flowDeleteList">${rows.map((row) => `<li>${esc(taskProjectsLabel(row, true))} · ${esc(row.task_id.slice(0, 8))}</li>`).join('')}</ul>`,
      (_, __, preview) => {
        preview.close()
        const confirmation = dialog('再次确认删除', `<p>确定删除这 ${rows.length} 条巡检批次及关联整改流程吗？</p>`,
          async () => {
            const result = await api(base + '/delete', { ids: rows.map((row) => row.task_id) })
            if (!active()) return
            selected.clear()
            criteria.page = 1
            await update()
            if (active()) message(`已删除 ${result.deleted} 条巡检批次。`, page, true)
          }, `删除 ${rows.length} 条巡检`, '', 'flowDeleteConfirm')
        $('[data-action=close]:not(.tool)', confirmation)?.focus()
      }, '继续删除')
  }
  let timer, stopImages,
    sequence = 0
  async function update() {
    clearTimeout(timer)
    const seq = ++sequence
    try {
      const data = await api(base + '?' + new URLSearchParams(criteria))
      if (!active() || seq !== sequence) return
      const { overview: o, items, total, size } = data
      currentItems = items
      for (const row of items) if (!row.can_delete) selected.delete(row.task_id)
      deleteBar.hidden = !data.has_deletable && !selected.size
      criteria.page = data.page
      if (!reporting && !scheduled) $('#stats').innerHTML = overview(o)
      stopImages?.()
      $('#results').innerHTML = items.length
        ? table(['巡检范围', '创建时间', '任务状态', '设备进度', '隐患', '操作'], items.map((t) => taskRow(t, reporting)))
        : criteria.q || (!reporting && criteria.state !== 'all') || criteria.days
          ? empty('没有匹配的任务', '请试试其他编号或调整筛选条件。', btn('clear', '清除筛选', '', '', scheduled ? 'network' : reporting ? 'report' : sampling ? 'random' : ''), 'search')
          : empty(
              scheduled ? '暂无网络巡检批次' : reporting ? '暂无已结束的巡检批次' : '还没有巡检任务',
              create ? '新建巡检后，可在这里核对范围并发起任务。' : '',
              create ? btn(sampling ? 'createRandom' : 'create', sampling ? '新建抽检' : '新建巡检', 'plus') : '',
            )
      stopImages = observeImages($('#results'))
      syncSelection()
      $('#pager').innerHTML =
        `<span>共 ${total} 条记录</span>` +
        (total > size
          ? `<div class="row"><button aria-label="上一页" ${data.page === 1 ? 'disabled' : ''} data-step="-1">${icon('chevron-left')}</button>${data.page} / ${Math.ceil(total / size)}<button aria-label="下一页" ${data.page * size >= total ? 'disabled' : ''} data-step="1">${icon('chevron-right')}</button></div>`
          : '')
      if (scheduled || (!reporting && o.running)) timer = setTimeout(update, scheduled && !o.running ? 15000 : 3000)
    } catch (e) {
      if (!active() || seq !== sequence) return
      if (!reporting && !scheduled) $('#stats').innerHTML = '<p class="muted">统计暂不可用</p>'
      $('#results').innerHTML = empty(
        '无法读取任务',
        e.message,
        btn('reload', '重新加载', 'refresh-cw'),
        'circle-alert',
      )
      $('#pager').textContent = ''
    }
  }
  if (!reporting) $('#filters').onclick = (e) => {
    if (!e.target.dataset.filter) return
    criteria.state = e.target.dataset.filter
    for (const b of $('#filters').children) b.setAttribute('aria-pressed', b === e.target)
    criteria.page = 1
    update()
  }
  $('#days').onchange = (e) => {
    criteria.days = +e.target.value
    criteria.page = 1
    update()
  }
  $('#search').oninput = (e) => {
    criteria.q = e.target.value
    criteria.page = 1
    clearTimeout(timer)
    sequence++
    timer = setTimeout(update, 260)
  }
  $('#pager').onclick = (e) => {
    const b = e.target.closest('[data-step]')
    if (b) {
      criteria.page += +b.dataset.step
      update()
    }
  }
  update()
  return () => { clearTimeout(timer); stopImages?.() }
}
actions.clear = (value) => {
  Object.assign(value === 'network' ? networkFilters : value === 'report' ? reportFilters : value === 'random' ? randomFilters : filters, { page: 1, state: value === 'report' ? 'done' : 'all', days: 0, q: '' })
  reload()
}
actions.createRandom = () => actions.create('', { dataset: { config: 'new' } })
actions.create = async (pid, b) => {
  const [directory, configs] = await Promise.all([api('/projects'), can('random') ? api('/inspection/configs') : []])
  const projects = directory.filter(p => can('inspect', p.project_id))
  const labels = projectLabels(projects)
  const sampling = Boolean(b?.dataset.config)
  if (sampling && !can('random')) throw Error('当前账号无 AI 抽检权限。')
  const availableModes = (sampling ? ['random'] : ['project', 'equipment']).map((key) => [key, modes[key]])
  const equipment = b?.dataset.device
  let mode = equipment ? 'equipment' : pid ? 'project' : b?.dataset.config ? 'random' : 'project'
  const d = dialog(
    '新建巡检',
    `<div class="seg wide">${availableModes
      .map(([v, k]) => `<button type="button" data-mode="${v}">${k}</button>`)
      .join('')}</div>
    <div id="scope"></div><p class="note">创建后先核对巡检范围。只有发起巡检时才会调用模型并可能产生费用。</p>`,
    async (v, fd) => {
      let payload
      if (mode === 'project') {
        const project_ids = fd.getAll('project')
        if (!project_ids.length) throw Error('请至少选择一个项目。')
        payload = { project_ids }
      } else if (mode === 'random') payload = { config_id: +v.config }
      else {
        const equipment_ids = v.devices.split(/[,，、\s]+/).filter(Boolean)
        if (!equipment_ids.length) throw Error('请填写设备编号。')
        payload = { equipment_ids, project_id: v.pid || null }
      }
      const t = await api(base, payload)
      Object.assign(filters, { page: 1, state: 'all', days: 0, q: '' })
      go('task', t.task_id)
    },
    '创建任务',
  )
  const scope = $('#scope', d)
  function switchMode(value) {
    if (!availableModes.some(([key]) => key === value)) return
    mode = value
    d.querySelectorAll('[data-mode]').forEach((el) =>
      el.setAttribute('aria-pressed', el.dataset.mode === mode),
    )
    if (mode === 'project') {
      scope.innerHTML =
        '<h3>选择项目</h3><div class="options">' +
        (projects
          .map(
            (p) =>
              `<label class="check"><input type="checkbox" name="project" value="${esc(p.project_id)}" ${!p.device_count ? 'disabled' : pid === p.project_id ? 'checked' : ''}>${esc(labels.get(p.project_id))}<span>${p.device_count} 台设备</span></label>`,
          )
          .join('') || '暂无可选项目') +
        '</div>'
    } else if (mode === 'equipment') {
      scope.innerHTML =
        select(
          '限定项目',
          'pid',
          opt('', '跨项目') +
            projects.map((p) => opt(p.project_id, labels.get(p.project_id), pid === p.project_id)).join(''),
          '',
        ) + area('设备编号', 'devices', 10000, '多个编号用逗号或换行分隔')
      $('textarea', scope).value = equipment || ''
    } else {
      const enabled = configs.filter((c) => c.enabled)
      scope.innerHTML =
        select(
          '抽检规则',
          'config',
          enabled.map((c) => opt(c.id, c.config_name, String(c.id) === b?.dataset.config)).join('') ||
            opt('', '暂无启用的规则'),
        ) + '<div id="rule"></div>'
      const sel = $('select', scope)
      sel.onchange = () => {
        const c = enabled.find((x) => x.id === +sel.value)
        if (c)
          $('#rule', scope).innerHTML = info({
            抽取项目: c.project_count,
            每项目设备: c.device_count || '全部有效设备',
            排除近期抽检: c.exclude_recent_days + ' 天',
          })
      }
      sel.onchange()
    }
  }
  $('.seg', d).onclick = (e) => {
    if (e.target.dataset.mode) switchMode(e.target.dataset.mode)
  }
  switchMode(mode)
}
actions.start = async (id) => {
  const [t, field] = await Promise.all([api(base + '/' + path(id) + '/status'), modelField()])
  if (!field) return
  if (t.status !== 0) {
    reload()
    return
  }
  const confirmation = dialog(
    '发起巡检？',
    `<div class="startModel">${field}${btn('configureInspection', 'AI 模型配置', 'sliders-horizontal', 'link')}</div>
     <small data-model-status role="status" class="green"></small>
     <p>将分析本批次 ${t.total_count} 台设备的现场画面。模型调用可能产生费用，发起后无法取消。</p>${t.inspection_mode === 'network' ? '' : '<p>录像会逐帧扫描，按关键帧调用模型。录像越长，耗时和费用可能越高。</p>'}${info({ 批次编号: id, 项目: taskProjectsLabel(t, true) })}${staffingNotice(t.projects || [])}`,
    async ({ model }) => {
      await api(base + '/' + path(id) + '/start', { model })
      go('task', id)
    },
    '确认发起',
  )
  $('select[name=model]', confirmation).onchange = () => { $('[data-model-status]', confirmation).textContent = '' }
}
function videoTime(ms) {
  if (!Number.isSafeInteger(ms) || ms < 0) return ''
  const two = (n) => String(n).padStart(2, '0')
  const seconds = Math.floor(ms / 1000)
  const hours = Math.floor(seconds / 3600)
  const fraction = ms % 1000 ? '.' + String(ms % 1000).padStart(3, '0') : ''
  return (hours ? two(hours) + ':' : '') + two(Math.floor(seconds / 60) % 60) + ':' + two(seconds % 60) + fraction
}
export function videoInterval(h) {
  const e = h.video_event
  return e ? `${videoTime(e.start_ms)} – ${videoTime(e.end_ms)}` : ''
}
actions.replayEvent = async (value) => {
  const { route, start, end } = JSON.parse(value)
  const { channel } = await api('/monitor/devices')
  const d = dialog('回放隐患时段', `<video class="scene" controls muted playsinline aria-label="巡检录像"></video>
    <p>录像 ${videoTime(start)} – ${videoTime(end)}</p><p role="status">正在载入录像…</p>`)
  const video = $('video', d)
  const note = $('[role=status]', d)
  let timer
  function stopAtEnd() {
    clearTimeout(timer)
    if (video.paused || video.seeking || video.playbackRate <= 0) return
    const remaining = end - video.currentTime * 1000
    if (remaining > 1) {
      timer = setTimeout(stopAtEnd, Math.max(10, remaining / video.playbackRate))
    } else {
      video.pause()
      video.currentTime = end / 1000
    }
  }
  video.onloadedmetadata = () => {
    video.currentTime = start / 1000
    note.textContent = ''
    video.play().catch(() => { note.textContent = '请点击播放查看该时段。' })
  }
  video.onplaying = video.onseeked = video.onratechange = stopAtEnd
  video.onpause = () => clearTimeout(timer)
  video.onplay = () => {
    if (video.currentTime * 1000 >= end - 1) video.currentTime = start / 1000
  }
  video.onerror = () => {
    video.hidden = true
    note.textContent = '无法回放原录像。请检查设备绑定、播放权限和录像格式，或查看巡检时的取证画面。'
  }
  video.src = '/monitor/play/' + path(channel) + '/events/' + route
  d.addEventListener('close', () => {
    clearTimeout(timer)
    video.onerror = null
    video.pause()
    video.removeAttribute('src')
    video.load()
  }, { once: true })
}
export function hazardRules(h) {
  const refs = Array.isArray(h.regulations) ? h.regulations : []
  const basis = h.regulation_basis || refs.map(r => `【${r.kind}】《${r.name}》${r.article}`).join('\n')
  const check = h.regulation_check || refs.map(r => r.verify).join('\n')
  const trace = h.knowledge
  const verified = refs.filter(r => r.verified && r.original_text)
  const quotes = h.regulation_quotes || verified.map(r => `${r.article}　${r.original_text}`).join('\n\n')
  const sources = h.regulation_sources || verified.map(r =>
    `《${r.name}》${r.version} ${r.source_locator}\n${r.source_url}\n来源文本SHA256：${r.source_sha256}`).join('\n\n')
  return {
    依据状态: trace?.status === '待核实' ? '待核实' : h.regulation_status,
    核验说明: h.regulation_verification || trace?.reason || '历史参考摘要，原文和适用版本待核实',
    [h.reference_only ? '参考条款' : '条款依据']: basis || '暂未匹配具体条款，需人工核实',
    [quotes ? '条款原文' : '参考要求']: quotes || h.regulation_summary,
    出处与版本: sources,
    现场核实: check,
    参考案例: h.case_ref && h.case_ref !== '无' ? h.case_ref : null,
    检索方式: trace ? [trace.algorithm, trace.embedding_model, trace.citation_model && '引用选择 ' + modelName(trace.citation_model)].filter(Boolean).join(' · ') : null,
    检索提示: trace?.warning,
    检索记录: trace ? `${trace.retrieved_at} · 候选 ${trace.candidates.length} 条 · 采用 ${trace.selected_ids.join('、') || '无'}` : null,
    降级原因: trace?.rejected_ids.length ? `以下引用未通过核对，须人工核实\n${trace.rejected_ids.join('\n')}` : null,
    待核实候选原文: trace?.status === '待核实' ? trace.candidates.map(c =>
      `《${c.name}》${c.article}\n${c.original_text}\n${c.source_url} ${c.source_locator}`).join('\n\n') : null,
    重大隐患依据: h.major_hazard_basis,
    核查要求: h.major_hazard_check,
  }
}

export function evidencePhoto(url, label, box) {
  return `<figure class="flowEvidence"><figcaption>${esc(label)}</figcaption>
    <button type="button" class="flowImageOpen" data-flow-enlarge aria-label="放大查看${esc(label)}" disabled hidden>
      <span class="evidenceFrame"><img data-flow-image="${esc(url)}" alt="${esc(label)}"
        ${box === undefined ? '' : `data-box="${esc(JSON.stringify(box))}"`}></span>
    </button>
    <span data-image-status role="status">正在加载照片…</span></figure>`
}

// 坐标沿用巡检原图的闭区间像素值。仅标出当前隐患，不复用同图其他隐患的框。
function markHazard(img, box) {
  const { naturalWidth: w, naturalHeight: h } = img
  if (!Array.isArray(box) || box.length !== 4 || !box.every(Number.isInteger)) return null
  const [x1, y1, x2, y2] = box
  if (x1 < 0 || y1 < 0 || x1 > x2 || y1 > y2 || x2 >= w || y2 >= h) return null
  const marker = document.createElement('span')
  marker.className = 'hazardBox'
  marker.setAttribute('aria-hidden', 'true')
  marker.style.inset = `${100 * y1 / h}% ${100 * (w - x2 - 1) / w}% ${100 * (h - y2 - 1) / h}% ${100 * x1 / w}%`
  img.after(marker)
  return marker
}

export function openEvidence(title, src, box) {
  const d = dialog(title, `<div class="evidenceFrame"><img class="flowImageFull" alt="${esc(title)}"></div>`,
    null, '', 'flowImageViewer')
  const img = $('img', d)
  img.onload = () => {
    img.parentElement.style.setProperty('--image-ratio', img.naturalWidth / img.naturalHeight)
    const marker = markHazard(img, box)
    if (!marker) return
    const toggle = document.createElement('button')
    toggle.type = 'button'
    toggle.className = 'link'
    toggle.textContent = '查看原图'
    toggle.onclick = () => {
      marker.hidden = !marker.hidden
      toggle.textContent = marker.hidden ? '显示红框' : '查看原图'
    }
    $('.body', d).append(toggle)
  }
  img.onerror = () => { $('.body', d).textContent = '照片无法显示' }
  img.src = src
  return d
}

export function bindEvidence(root) {
  const urls = new Set()
  const previews = new Set()
  let disposed = false
  async function load(figure) {
    const img = $('img', figure)
    const button = $('[data-flow-enlarge]', figure)
    const status = $('[data-image-status]', figure)
    try {
      const blob = await api(img.dataset.flowImage)
      if (disposed || !img.isConnected) return
      const src = URL.createObjectURL(blob)
      urls.add(src)
      img.onload = () => {
        if (img.hasAttribute('data-box')) {
          const marker = markHazard(img, JSON.parse(img.dataset.box))
          const label = marker ? '红框为 AI 标注，位置待核实' : '巡检原图（暂无可靠定位）'
          $('figcaption', figure).textContent = label
          img.alt = marker ? '隐患位置（AI 标注）' : label
          button.setAttribute('aria-label', '放大查看' + img.alt)
        }
        status.hidden = true
        button.hidden = button.disabled = false
      }
      img.onerror = () => { status.textContent = '照片无法显示' }
      img.src = src
    } catch (error) {
      if (!disposed && img.isConnected) status.textContent = error.message || '照片暂不可用'
    }
  }
  const observer = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (!isIntersecting) continue
      observer.unobserve(target)
      load(target)
    }
  }, { rootMargin: '120px' })
  root.querySelectorAll('.flowEvidence').forEach(figure => observer.observe(figure))
  function enlarge(event) {
    const button = event.target.closest('[data-flow-enlarge]')
    if (!button) return
    const img = $('img', button)
    const preview = openEvidence(img.alt, img.src, JSON.parse(img.dataset.box || 'null'))
    previews.add(preview)
    preview.addEventListener('close', () => previews.delete(preview), { once: true })
  }
  root.addEventListener('click', enlarge)
  return () => {
    disposed = true
    observer.disconnect()
    root.removeEventListener('click', enlarge)
    previews.forEach(preview => preview.close())
    urls.forEach(url => URL.revokeObjectURL(url))
  }
}

export function observationInfo(h) {
  const e = h.video_event
  const time = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' })
  const span = e ? (e.last_seen_ms ?? e.end_ms) - e.start_ms
    : h.first_seen_at && h.last_seen_at ? Date.parse(h.last_seen_at) - Date.parse(h.first_seen_at) : null
  return { 观测命中: h.observation_count ?? e?.observations, 首次观测: e ? videoTime(e.start_ms) : h.first_seen_at ? time.format(new Date(h.first_seen_at)) : null,
    末次观测: e ? videoTime(e.last_seen_ms ?? e.end_ms) : h.last_seen_at ? time.format(new Date(h.last_seen_at)) : null,
    首末观测跨度: span == null ? null : `${span / 1000} 秒` }
}

function hazard(h, replay = '', photo = '', controls = '', anchor = '') {
  const e = h.video_event
  return `<details class="hazard"${anchor ? ` data-report-hazard="${anchor}"` : ''}><summary><span class="${{ 高: 'red', 中: 'amber', 低: 'blue' }[h.severity] || ''}">${esc(h.severity)}风险</span>　${esc(h.title)}
    ${e ? `<small class="muted videoInterval">录像 ${videoInterval(h)} · ${esc(e.observations)} 个关键帧</small>` : ''}</summary>
    ${e && replay ? btn('replayEvent', '回放时段', 'play', '', JSON.stringify({ route: replay, start: e.start_ms, end: e.end_ms })) : ''}
    ${e ? info({ 首末帧号: `${e.start_frame} – ${e.end_frame}`, 取证时间: videoTime(h.frame_time_ms), 跟踪目标: e.target_id ? `${e.target_type} #${e.target_id}` : null }) : ''}
    ${info({ 项目: h.project_id ? projectName(h) : null, 设备: h.equipment_id, 位置: h.location, 证据: h.evidence, ...observationInfo(h), ...hazardRules(h), 可能后果: h.consequence, 即时处置: h.recommendation, 整改措施: h.rectification, 重大隐患初筛: h.major_hazard_status, 复核说明: h.major_hazard_reason, 需复核: h.review_required == null ? null : h.review_required ? '是' : '否', 来源: h.media_path, 帧号: h.frame_index })}
    ${controls}${photo}
    <details><summary>完整识别信息</summary><pre>${esc(JSON.stringify(h, null, 2))}</pre></details></details>`
}
export { hazard }
function report(r, url, marked, replay, reviewFrame, reviewHazard, gallery, label, anchor) {
  const judgement = r.status === 'unable_to_judge' ? '画面不清，无法判定' : r.visibility === 'partial' ? '仅局部可判定' : ''
  const quality = r.quality
  const notes = r.review_notes.filter(note => note !== '画面不清，无法判定。请补充清晰、无遮挡的原始现场画面。')
  return `<article class="report" data-report-frame="${anchor}">${url ? `<a href="#" data-report-image="${marked || url}" aria-label="查看完整画面"><img class="scene" data-report-image="${marked || url}" alt="查看完整画面"></a>` : ''}
    <div><h3>${judgement || `${esc(r.site_type)} · ${label || `${r.hazard_count} 条隐患`}`}</h3>${judgement ? `<p class="amber">${icon('circle-alert', 17)} ${r.status === 'unable_to_judge' ? '请补充清晰、无遮挡的原始画面后重新巡检。' : `可辨区域发现 ${r.hazard_count} 条隐患，其余区域需补拍核实。`}</p>` : ''}${r.status === 'unable_to_judge' ? '' : `<p>${esc(r.scene)}</p>`}
    ${marked ? `<a href="#" data-report-image="${url}">查看原图</a>` : ''}
    ${notes.map((n) => `<p class="amber">${esc(n)}</p>`).join('')}
    ${reviewFrame}${r.hazards.map((h, i) => hazard(h, replay, gallery(h), reviewHazard(i), anchor + '-' + i)).join('')}
    ${quality ? `<details><summary>画面质量与处理记录</summary>${info({ 亮度: quality.brightness + ' / 255', 清晰度: quality.sharpness, 暗区占比: Math.round(quality.dark_fraction * 100) + '%', 过曝占比: Math.round(quality.bright_fraction * 100) + '%', 低纹理区域: Math.round(quality.flat_fraction * 100) + '%', 镜头偏移: quality.camera_shift, 鱼眼校正: quality.fisheye, 辅助处理: quality.enhancements?.join('、') || '原始画面', 质量提示: quality.issues?.join('；') })}</details>` : ''}
    <details><summary>文件信息</summary>${info({ 原图: r.original_path, 标注图: r.annotated_path, 画面尺寸: r.image_width + ' × ' + r.image_height })}</details></div></article>`
}
function frameTitle(f, video, first) {
  const name = esc(f.media_path.split(/[\\/]/).pop())
  if (!video) return `<p class="muted">${name}${f.frame_index == null ? '' : ' · 第 ' + esc(f.frame_index) + ' 帧'}</p>`
  const summary = first ? `<h3>${name} · ${videoTime(video.duration_ms)}</h3>
    <p class="muted">扫描 ${count(video.decoded_count)} 帧 · 检查 ${count(video.keyframe_count)} 个关键帧 · 模型请求 ${count(video.model_calls)} 次 · 合并后 ${count(video.event_count)} 条隐患</p>${video.unjudgeable_count || video.limited_count ? `<p class="amber">${count(video.unjudgeable_count)} 个关键帧无法判定，${count(video.limited_count)} 个关键帧仅局部可判定。请查看保留的质量复核画面。</p>` : ''}` : ''
  return summary + `<p class="muted">取证画面 ${videoTime(f.frame_time_ms)} · 第 ${esc(f.frame_index)} 帧</p>`
}
export async function task({ page, header, active, id }) {
  const url = base + '/' + path(id)
  const [, , focused, frameFocus, hazardFocus] = location.hash.split('/')
  const controls = detectionControls(id, image, evidencePhoto, bindEvidence)
  const unbind = controls.bind(page)
  let timer, stopImages
  async function read() {
    try {
      const t = await api(url)
      if (!active()) return
      const ready = t.finished && t.success_count > 0
      let feedbackError = ''
      if (ready && t.project_count) {
        try { await controls.sync() } catch (err) { feedbackError = err.message }
        if (!active()) return
      }
      const observations = t.details.reduce((total, device) => total + (device.result?.results || []).reduce(
        (n, frame) => n + frame.report.hazards.reduce((sum, h) => sum + (h.observation_count ?? h.video_event?.observations ?? 1), 0), 0), 0)
      header(
        '任务详情',
        t.status === 0 && can('inspect')
          ? btn('start', '发起巡检', 'play', 'primary', id)
          : ready && can('reports')
            ? (t.project_count ? btn('reportDraft', '批次专报', 'file-text', '', id) : '') + download(id)
            : tool('reload', '刷新', 'refresh-cw'),
      )
      const opened = new Set(
        [...page.querySelectorAll('details[open][data-device]')].map((el) => el.dataset.device),
      )
      stopImages?.()
      page.innerHTML = `<section class="panel padded"><div class="split"><h2>${modes[t.inspection_mode] || '设备巡检'}</h2>${status(t)}</div>
      <div class="row wrap muted">批次 ${esc(id)} ${tool('copy', '复制编号', 'copy', id)}</div>
      <p class="muted">所属项目：${esc(taskProjectsLabel(t))}</p>
      <p class="muted">所属市区：${esc(locationText(t.locations) || '未登记')}</p>
      <p class="muted">巡检模型：${t.status === 0 ? '发起时选择' : esc(modelName(t.ai_model))}</p>
      <progress max="100" value="${t.progress}" aria-label="巡检进度"></progress>
      <div class="split wrap"><span>${t.progress_text} · 完成 ${t.completed_count}/${t.total_count} 台</span><span>成功 ${t.success_count}　失败 ${t.fail_count}　隐患 ${t.hazard_count} 条${ready ? ` · 命中 ${observations} 次` : ''}</span></div>
      ${t.quality_review_count ? '<p class="amber">有画面因质量问题无法完整判定，请核实设备报告并补充清晰画面。</p>' : ''}
      <p class="muted">创建于 ${date(t.created_at)} ${t.end_time ? '　结束于 ' + date(t.end_time) : t.status === 1 ? '　每 3 秒自动刷新' : ''}</p>
      ${ready ? `<div class="row wrap">${btn('raw', '查看原始清单', 'file-text', '', id)}${controls.export()}${t.project_count ? '' : '<small>此批次没有项目快照，仅支持原始清单。</small>'}</div>` : ''}
      ${feedbackError ? `<p class="red" role="status">无法加载初筛反馈。${esc(feedbackError)}</p>` : ''}</section>
      ${
        t.projects?.length
          ? `<h2>项目进度</h2><section class="panel">${table(
              ['项目', '市', '区', '完成设备', '状态', '隐患', '整改流程'],
              t.projects.map((p) => {
                const qualityPending = t.details.some(d => d.project_id === p.project_id && (d.result?.unjudgeable_count || d.result?.limited_count))
                return [
                  esc(projectName(p)),
                  esc(p.city || '未登记'),
                  esc(p.district || '未登记'),
                  p.completed_count + '/' + p.total_count,
                  status({ ...p, quality_review_count: qualityPending }),
                  p.hazard_count,
                  rectificationStatus(p.rectification, id) || (qualityPending ? '画面质量待复核' : t.finished && !p.hazard_count && p.success_count ? '未发现隐患' : '—'),
                ]
              }),
            )}</section>`
          : ''
      }
      <h2>设备报告</h2><p class="muted">AI 初筛结果需现场核实。${t.details.some(d => d.result?.videos?.length) ? '录像时段按首次和末次发现标注，连续出现的同一隐患只计一次。' : ''}</p>
      <section class="panel padded">${t.details
        .map(
          (
            d,
            i,
          ) => `<details data-device="${d.id}" ${opened.has(String(d.id)) || (t.finished && (focused ? focused === String(d.id) : !i)) ? 'open' : ''}><summary>${esc(d.equipment_id)}　${esc(d.status_name)} · ${d.hazard_count} 条隐患${d.result?.unjudgeable_count || d.result?.limited_count ? ' · 画面质量待复核' : ''}</summary>
      <p class="muted">所属项目：${esc(projectName(d))}</p>
      ${d.error_message ? `<p class="red">${esc(d.error_message)}</p>` : ''}
      ${
        d.result?.results
          .map((f, j) => {
            if (f.evidence_only && !(focused === String(d.id) && frameFocus === String(j))) return ''
            const src = image(id, d.id, j)
            const gallery = h => h.evidence_frames?.length > 1 ? `<div class="row wrap detection-actions">${h.evidence_frames.map(ref => {
              const capture = d.result.results[ref.image_index]
              return `<a class="link" href="#" data-report-image="${image(id, d.id, ref.image_index)}">${ref.image_index === j ? '代表画面' : capture?.frame_time_ms != null ? `取证 ${videoTime(capture.frame_time_ms)}` : `取证图 ${ref.image_index + 1}`}</a>`
            }).join('')}</div>` : ''
            return (
              frameTitle(f, d.result.videos?.find(v => v.media_path === f.media_path), d.result.results[j - 1]?.media_path !== f.media_path) +
              report(f.report, src, f.report.annotated_path ? src + '?marked=true' : '',
                can('monitor') ? `${path(id)}/${d.id}/${j}` : '',
                controls.markup(d, j, -1, !['unjudgeable', 'partial'].includes(f.report.visibility) && !f.report.hazards.length && !f.predictions?.length && !f.evidence_only),
                hazardIndex => controls.markup(d, j, hazardIndex), gallery,
                f.audit_sample ? '抽样复核画面' : f.evidence_only ? '补充证据' : '', `${d.id}-${j}`)
            )
          })
          .join('') || ''
      }</details>`,
        )
        .join('')}</section>`
      stopImages = observeImages(page)
      if (t.finished && /^\d+$/.test(focused || '')) {
        const box = $(`details[data-device="${focused}"]`, page)
        if (box) box.open = true
        const frame = /^\d+$/.test(frameFocus || '') ? $(`[data-report-frame="${focused}-${frameFocus}"]`, page) : null
        const item = frame && /^\d+$/.test(hazardFocus || '') ? $(`[data-report-hazard="${focused}-${frameFocus}-${hazardFocus}"]`, page) : null
        if (item) item.open = true
        const focusTarget = document.body.dataset.demo ? (frame || box) : (item || frame || box)
        focusTarget?.scrollIntoView({ block: 'start' })
      }
      if (t.status === 1) timer = setTimeout(read, 3000)
    } catch (e) {
      if (active()) page.innerHTML = empty('无法获取巡检结果', e.message, btn('reload', '重试'))
    }
  }
  read()
  return () => { clearTimeout(timer); stopImages?.(); unbind() }
}
actions.raw = async (id) => {
  const r = await api(base + '/' + path(id) + '/rectification-list')
  const d = dialog(
    '原始清单',
    (can('reports') ? download(id) : '') +
      info({ 巡检模型: modelName(r.ai_model) }) +
      `<h3>隐患记录 · ${r.item_count} 条 · 命中 ${r.observation_count ?? r.item_count} 次</h3>` +
      r.items.map(h => hazard(h, '', h.image_index == null ? '' : (h.evidence_frames?.length ? h.evidence_frames :
        [{ image_index: h.image_index, bbox_pixels: h.bbox_pixels }]).map(ref => evidencePhoto(
          image(id, h.task_detail_id, ref.image_index), ref.image_index === h.image_index ? '巡检原图' : '补充取证', ref.bbox_pixels ?? null)).join(''))).join('') +
      r.review_frames
        .map((f) =>
          info({ 项目: projectName(f), 复核设备: f.equipment_id, 取证时间: videoTime(f.frame_time_ms), 帧号: f.frame_index, 复核提示: f.review_notes.join('；') }),
        )
        .join('') +
      r.failed_devices.map((d) => info({ 项目: projectName(d), 失败设备: d.equipment_id, 原因: d.error_message })).join(''),
  )
  d.addEventListener('close', bindEvidence(d), { once: true })
}
actions.generate = async (id) => {
  const r = await api(base + '/' + path(id) + '/rectification-list', {})
  const n = r.projects.filter((p) => p.list_id).length
  if (!n) throw Error('没有可生成清单的隐患。')
  reload()
}
