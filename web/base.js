export const $ = (s, root = document) => root.querySelector(s)
export const esc = (v) =>
  String(v ?? '').replace(
    /[&<>"']/g,
    (s) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[s],
  )
export const path = encodeURIComponent
export const projectName = (project) => {
  const name = String(project?.project_name ?? '').trim()
  return name && name.toLowerCase() !== String(project?.project_id ?? '').trim().toLowerCase() ? name : '项目名称未登记'
}
// 用档案 ID 保留实体。名称相同才补地区；仍有歧义时明确标注档案编号。
export function projectLabels(projects, showArea = false) {
  const unique = new Map(projects.map(p => [p.project_id, p]))
  const counts = new Map(), locations = new Map()
  for (const p of unique.values()) {
    const name = projectName(p)
    const area = [p.city, p.district].filter(Boolean).join(' · ')
    const key = JSON.stringify([name, area])
    counts.set(name, (counts.get(name) || 0) + 1)
    locations.set(key, (locations.get(key) || 0) + 1)
  }
  const labels = new Map()
  for (const [id, p] of unique) {
    const name = projectName(p)
    const area = [p.city, p.district].filter(Boolean).join(' · ')
    const parts = [name]
    if (area && (showArea || counts.get(name) > 1)) parts.push(area)
    if (id && (locations.get(JSON.stringify([name, area])) > 1 || name === '项目名称未登记')) {
      parts.push('档案编号 ' + id)
    }
    labels.set(id, parts.join(' · '))
  }
  return labels
}

export function staffingNotice(projects, link = true) {
  const labels = projectLabels(projects)
  const issues = projects.filter(p => p.inspection_warnings?.length)
  if (!issues.length) return ''
  const lines = issues.map(p => {
    const name = esc(labels.get(p.project_id))
    const target = link && can('projects', p.project_id) ? `<a href="#project/${path(p.project_id)}">${name}</a>` : name
    return `<li>${link ? target + ' · ' : ''}${esc(p.inspection_warnings.join('，'))}</li>`
  })
  return `<aside class="staffingNotice wide"><strong>${icon('triangle-alert', 17)}整改岗位待补齐</strong>
    <ul>${lines.join('')}</ul>仍可巡检。请联系对应单位主账号在项目详情配置人员，以免隐患无法交接、领取或审核。</aside>`
}
export const date = (v) => (v ? esc(v.replace('T', ' ').slice(0, 16)) : '—')
export const icon = (name, size = 19) =>
  `<svg class="icon" width="${size}" height="${size}" aria-hidden="true"><use href="/web/icons.svg#${name}"/></svg>`
export const btn = (act, text, symbol = '', kind = '', value = '') =>
  `<button type="button" data-action="${act}" data-value="${esc(value)}" class="${kind}">${symbol ? icon(symbol) : ''}${esc(text)}</button>`
export const tool = (act, title, symbol, value = '') =>
  `<button type="button" data-action="${act}" data-value="${esc(value)}" class="tool" aria-label="${esc(title)}" title="${esc(title)}">${icon(symbol, 20)}</button>`
export const opt = (v, label, selected = false) =>
  `<option value="${esc(v)}" ${selected ? 'selected' : ''}>${esc(label)}</option>`
export const field = (label, name, value = '', attrs = 'required', type = 'text') =>
  `<label>${label}<input name="${name}" type="${type}" value="${esc(value)}" ${attrs}></label>`
export const passwords = () =>
  field(
    '设置密码',
    'password',
    '',
    'required autocomplete="new-password" minlength="8" maxlength="128" placeholder="8 至 128 个字符"',
    'password',
  ) +
  field(
    '确认密码',
    'confirm',
    '',
    'required autocomplete="new-password" maxlength="128" placeholder="再次输入密码"',
    'password',
  )
export function checkPassword(values) {
  if (!values.password.trim() || values.password !== values.confirm)
    throw Error('请确认密码非空，且两次输入一致。')
}
export const area = (label, name, max = 1000, placeholder = '') =>
  `<label class="wide">${label}<textarea required rows="3" name="${name}" maxlength="${max}" placeholder="${esc(placeholder)}"></textarea></label>`
export const select = (label, name, options, attrs = 'required') =>
  `<label>${label}<select name="${name}" ${attrs}>${options}</select></label>`
export const check = (label, name, on = true) =>
  `<label class="check"><input type="checkbox" name="${name}" ${on ? 'checked' : ''}>${esc(label)}</label>`
export const submit = (text, kind = 'primary') =>
  `<button type="submit" class="${kind}">${esc(text)}</button>`
export const photo = (title, name, required = true) =>
  field(title, name, '', `accept="image/jpeg,image/png,image/webp" ${required ? 'required' : ''}`, 'file')
export const empty = (title, desc = '', actions = '', sym = 'inbox') =>
  `<div class="empty">${icon(sym, 34)}<h3>${esc(title)}</h3>${desc ? `<p>${esc(desc)}</p>` : ''}${actions}</div>`
export const loading = '<p class="loading" role="status">正在加载…</p>'
export const info = (entries) =>
  `<dl>${Object.entries(entries)
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`)
    .join('')}</dl>`
export const table = (cols, rows, none = '暂无记录') =>
  rows.length
    ? `<div class="scroll"><table><thead><tr>${cols.map((c) => `<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((v, i) => `<td data-label="${cols[i]}">${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`
    : empty(none)
export const roles = {
  owner_lead: '建设单位负责人',
  owner_staff: '其他管理人员',
  manager: '项目经理',
  technical_lead: '技术负责人',
  safety: '安全员',
  site_staff: '施工员',
  quality_staff: '质量员',
  subcontract_lead: '专业分包负责人',
  chief_supervisor: '总监理工程师',
  professional_supervisor: '专业监理工程师',
  site_supervisor: '监理员',
  regulator: '住建局审核',
  dispatcher: '派单人',
  worker: '整改人员',
  contractor: '建工单位负责人',
  supervisor: '监理单位审核（原岗位）',
}
export const roleUnits = {
  owner_lead: '建设单位', owner_staff: '建设单位',
  manager: '施工企业', safety: '施工企业', worker: '施工企业', contractor: '施工企业',
  technical_lead: '施工企业', site_staff: '施工企业', quality_staff: '施工企业', subcontract_lead: '施工企业',
  chief_supervisor: '监理单位', professional_supervisor: '监理单位', site_supervisor: '监理单位', supervisor: '监理单位',
  regulator: '住建局',
}
export const levels = ['平台管理员', '一级账号', '二级账号']
export const orgTypes = ['住建局', '建设单位', '监理单位', '施工企业']
export const creditInput = (name = 'credit_code', value = '', readOnly = false) =>
  field(
    '统一社会信用代码',
    name,
    value,
    (readOnly ? 'readonly ' : '') + 'required autocomplete="off" autocapitalize="characters" spellcheck="false" ' +
      'pattern="[0-9A-HJ-NP-RT-UW-Ya-hj-np-rt-uw-y]{2}[0-9]{6}[0-9A-HJ-NP-RT-UW-Ya-hj-np-rt-uw-y]{10}" ' +
      'title="请填写证照上的 18 位统一社会信用代码" placeholder="18 位数字或字母"',
  )
document.addEventListener('input', (e) => {
  if (e.target.name?.endsWith('credit_code') && !e.isComposing) {
    const input = e.target
    const pos = input.selectionStart
    const normalized = input.value.trim().toUpperCase()
    if (normalized !== input.value) {
      input.value = normalized
      input.setSelectionRange(pos, pos)
    }
  }
})
export const phoneInput = (required = true) =>
  field(
    required ? '手机号码' : '手机号码（选填）',
    'phone',
    '',
    `${required ? 'required' : ''} autocomplete="tel" inputmode="tel" pattern="1[3-9][0-9]{9}" maxlength="11" placeholder="11 位手机号码"`,
    'tel',
  )
export const state = { user: null, route: '', id: '', version: 0 }
export const monitorLink = (pid = '', device = '', label = '查看画面') =>
  can('monitor') && (!pid || can(state.user.account_level === 2 ? 'tasks' : 'projects', pid))
    ? `<a class="button" href="#monitor${pid ? '/' + path(JSON.stringify([pid, device])) : ''}">${icon('cctv', 17)}${esc(label)}</a>` : ''
export const globalCan = (key) => Boolean(state.user?.permissions?.global.includes(key))
export const admin = () => globalCan('manage')
export const has = (pid, ...list) =>
  state.user?.roles.some((r) => r.project_id === pid && (!list.length || list.includes(r.role_code)))
export function can(key, pid) {
  const access = state.user?.permissions
  if (!access) return false
  if (state.user.account_level === 0) {
    if (key === 'guard' || key?.startsWith('guard-')) return access.global.includes('operations')
    return access.global.includes(key)
  }
  if (access.global.includes(key)) return true
  if (key === 'flows') return ['施工企业', '监理单位'].includes(state.user.role_type) ||
    ['tasks', 'reviews', 'orders'].some((capability) => can(capability))
  if (key === 'projects' && pid === undefined && access.global.includes('create_project')) return true
  if (pid !== undefined) return Object.hasOwn(access.projects, pid) && access.projects[pid].includes(key)
  return Object.values(access.projects).some((keys) => keys.includes(key))
}
export const actions = {}
export const reload = () => window.dispatchEvent(new Event('reloadview'))
export function go(route, id = '') {
  const hash = '#' + route + (id ? '/' + path(id) : '')
  if (location.hash === hash) reload()
  else location.hash = hash
}
export async function api(
  url,
  body,
  method = body === undefined ? 'GET' : 'POST',
  token = sessionStorage.getItem('auth'),
) {
  const headers = {}
  if (token) headers.Authorization = 'Bearer ' + token
  if (body !== undefined && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(body)
  }
  let res
  try {
    res = await fetch(url, { method, headers, body, cache: 'no-store' })
  } catch {
    throw Error('服务连接中断。请检查本机服务，提交操作请先核对结果。')
  }
  if (!res.ok) {
    const { detail } = await res.json().catch(() => ({}))
    if (res.status === 401 && token && token === sessionStorage.getItem('auth')) {
      sessionStorage.removeItem('auth')
      const userId = state.user?.id ?? null
      state.user = null
      window.dispatchEvent(new CustomEvent('identity', { detail: { userId } }))
    }
    const msg = Array.isArray(detail)
      ? detail.map((x) => x.loc.slice(1).join('.') + ' ' + x.msg).join('，')
      : detail
    throw Object.assign(Error(msg || '请求失败（' + res.status + '），请检查服务后重试。'), { status: res.status })
  }
  return res.headers.get('content-type')?.includes('application/json') ? res.json() : res.blob()
}
export function message(msg, root = $('dialog[open]:last-of-type') || $('#page'), good = false) {
  let box = $('.notice', root)
  if (!box) {
    box = document.createElement('div')
    if (root.tagName === 'DIALOG') $('.body', root).prepend(box)
    else root.prepend(box)
  }
  box.className = 'notice ' + (good ? 'green' : 'red')
  box.setAttribute('role', 'alert')
  box.textContent = msg
  box.scrollIntoView({ block: 'nearest' })
}
export async function busy(button, fn) {
  if (button?.disabled) return
  const root = button?.closest('dialog') || $('#page'),
    version = state.version
  if (button) {
    button.disabled = true
    button.setAttribute('aria-busy', 'true')
  }
  try {
    await fn()
  } catch (err) {
    if (version === state.version) message(err.message, root.open ? root : $('#page'))
  } finally {
    if (button) {
      button.disabled = false
      button.removeAttribute('aria-busy')
    }
  }
}
// 单次请求结束后再计时，避免慢响应覆盖新数据。弹窗办理中保留当前快照。
export function watchUpdates(active, delay, refresh, onError) {
  let timer, busy = false, stopped = false
  const available = () => !stopped && active() && !document.hidden && !$('dialog[open]')
  function schedule() {
    clearTimeout(timer)
    const ms = delay()
    if (ms && !stopped && active() && !document.hidden) timer = setTimeout(check, ms)
  }
  async function check() {
    if (busy || stopped || !active()) return
    busy = true
    try {
      if (available()) await refresh(available)
    } catch (error) {
      if (available()) onError(error)
    } finally {
      busy = false
      schedule()
    }
  }
  window.addEventListener('focus', check)
  document.addEventListener('visibilitychange', check)
  schedule()
  return () => {
    stopped = true
    clearTimeout(timer)
    window.removeEventListener('focus', check)
    document.removeEventListener('visibilitychange', check)
  }
}

// 不支持 field-sizing 的浏览器也保持正文单层滚动。切换巡检范围或生成草稿时会替换编辑框。
function sizeDialogEditors(d, body) {
  if (CSS.supports('field-sizing: content')) return
  function fit(editors = [...body.querySelectorAll('textarea')]) {
    if (!d.open || !editors.length) return
    const top = body.scrollTop
    // 编辑框临时收起时也要保留滚动条宽度，否则恢复后多出的折行会被截断。
    body.style.scrollbarGutter = 'stable'
    for (const editor of editors) editor.style.height = '0'
    const heights = editors.map(t => t.scrollHeight + t.offsetHeight - t.clientHeight)
    editors.forEach((t, i) => { t.style.height = heights[i] + 'px' })
    body.scrollTop = top
  }
  body.addEventListener('input', e => {
    if (e.target.matches('textarea')) fit([e.target])
  })
  const additions = new MutationObserver(records => {
    if (records.some(r => [...r.addedNodes].some(n => n.matches?.('textarea') || n.querySelector?.('textarea')))) fit()
  })
  additions.observe(body, { childList: true, subtree: true })
  let width
  const resize = new ResizeObserver(([entry]) => {
    if (width === entry.contentRect.width) return
    width = entry.contentRect.width
    fit()
  })
  resize.observe(body)
  d.addEventListener('close', () => {
    additions.disconnect()
    resize.disconnect()
  }, { once: true })
}

export function dialog(title, body, onSubmit, ok = '保存', kind = '', submitKind = 'primary') {
  const d = document.createElement('dialog')
  d.className = kind
  d.setAttribute('aria-label', title)
  d.innerHTML = `<div class="dialogHead"><h2>${esc(title)}</h2>${tool('close', '关闭', 'x')}</div>
    <form><div class="body" tabindex="0" role="region" aria-label="弹窗内容">${body}</div>${onSubmit ? `<footer>${btn('close', '取消')}${submit(ok, submitKind)}</footer>` : ''}</form>`
  document.body.append(d)
  d.onclose = () => d.remove()
  d.oncancel = (e) => {
    if ($('[aria-busy]', d)) e.preventDefault()
  }
  d.onsubmit = (e) => {
    e.preventDefault()
    const values = new FormData(e.target)
    busy(e.submitter, async () => {
      await onSubmit(Object.fromEntries(values), values, d)
      d.close()
    })
  }
  d.showModal()
  sizeDialogEditors(d, $('.body', d))
  return d
}
actions.close = (_, b) => {
  const d = b.closest('dialog')
  if (!$('[type=submit][aria-busy]', d)) d.close()
}
actions.reload = reload
actions.copy = async (value, b) => {
  await navigator.clipboard.writeText(value || $('textarea', b.closest('dialog')).value)
  let label = b.parentNode.querySelector('.copied')
  if (!label) {
    label = document.createElement('span')
    label.setAttribute('role', 'status')
    label.className = 'copied green'
    b.after(label)
  }
  label.textContent = '已复制'
}
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-action]')
  if (b?.dataset.action === 'close') return actions.close('', b)
  if (b && ['menu', 'closeMenu'].includes(b.dataset.action)) return actions[b.dataset.action]?.()
  if (b && actions[b.dataset.action]) busy(b, () => actions[b.dataset.action](b.dataset.value, b))
})
document.addEventListener(
  'error',
  (e) => {
    if (e.target.tagName === 'IMG' && e.target.classList.contains('scene')) {
      const alt = document.createElement('span')
      alt.className = 'missing'
      alt.textContent = '画面不可用'
      e.target.replaceWith(alt)
    }
  },
  true,
)
