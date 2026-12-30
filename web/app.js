import {
  $,
  actions,
  api,
  btn,
  can,
  checkPassword,
  dialog,
  empty,
  esc,
  go,
  icon,
  info,
  levels,
  loading,
  passwords,
  projectName,
  reload,
  roles,
  state,
  tool,
} from './base.js'
import { tasks, task, random, network, networkDemo, reports } from './inspections.js'
import { projects, project, projectCreate, configs, people, notes } from './management.js'
import { flows, flow, lists, list, orders, progress, reviews, batchOrders, batchReviews, detail, inbox, sms } from './workflow.js'
import { overview } from './overview.js?v=polished-4s'
import { monitor } from './monitor.js?v=instant-filters'
import { operations, devices, jobs } from './operations.js'
import { guardViews, guardBadge } from './guardian.js'
import { modelSettings } from './models.js'
import { knowledgeSettings } from './knowledge.js'

const views = {
  ...guardViews,
  operations: ['平台运行总览', 'monitor-check', operations],
  'ops-devices': ['项目与设备', 'building-2', devices],
  'ops-tasks': ['巡检任务监控', 'activity', jobs],
  sms: ['短信服务', 'send', sms],
  monitor: ['视频监控', 'cctv', monitor],
  'overview-screen': ['安全监管大屏', 'monitor-check', overview('screen')],
  'overview-safety': ['全域安全态势', 'activity', overview('safety')],
  'overview-risks': ['风险隐患治理', 'shield-check', overview('risks')],
  'overview-devices': ['设备监管', 'video', overview('devices')],
  tasks: ['主动巡检', 'clipboard-list', tasks],
  random: ['AI 抽检', 'scan-line', random],
  network: ['网络巡检', 'calendar-days', network],
  projects: ['项目与设备', 'building-2', projects],
  configs: ['抽检规则', 'sliders-horizontal', configs],
  'ai-models': ['AI 模型配置', 'layers', modelSettings],
  knowledge: ['规范知识库', 'folder-open', knowledgeSettings],
  lists: ['整改清单', 'list-checks', lists],
  orders: ['整改工单', 'square-check-big', orders],
  progress: ['整改进度', 'chart-no-axes-column', progress],
  reviews: ['整改审核', 'clipboard-check', reviews],
  flows: ['整改流程', 'activity', flows],
  flow: ['整改流程', 'flows', flow],
  reports: ['监管报表', 'file-spreadsheet', reports],
  digital: ['数字员工', 'user-round', async ctx => (await import('./employees.js')).employees(ctx)],
  logs: ['巡查日志', 'clipboard-list', notes('logs')],
  opinions: ['核查意见', 'file-text', notes('opinions')],
  people: ['单位与人员', 'users', people],
  inbox: ['消息中心', 'bell', inbox],
  task: ['任务详情', 'tasks', task],
  'network-task': ['网络巡检详情', 'network', task],
  'network-demo': ['网络巡检演示', 'network', networkDemo],
  project: ['项目详情', 'projects', project],
  'project-create': ['新建项目', 'projects', projectCreate],
  list: ['清单详情', 'lists', list],
  'batch-orders': ['批次整改工单', 'orders', batchOrders],
  'batch-reviews': ['批次整改审核', 'reviews', batchReviews],
  detail: ['整改详情', 'orders', detail],
}
const groups = {
  数据总览: ['overview-screen', 'overview-safety', 'overview-risks', 'overview-devices', 'monitor'],
  巡检管理: ['random', 'network', 'tasks', 'projects', 'configs', 'reports', 'digital'],
  隐患整改: ['flows', 'lists', 'orders', 'reviews', 'progress'],
  现场监理: ['logs', 'opinions'],
}
const operationsGroups = {
  运行监控: ['operations', 'guard', 'ops-tasks', 'ops-devices'],
  智能运维: ['guard-assistant', 'guard-alerts', 'guard-reports'],
  系统管理: ['people', 'ai-models', 'knowledge', 'sms', 'guard-policy', 'guard-log'],
}
const homeOrder = ['operations', 'tasks', 'orders', 'lists', 'reviews', 'logs', 'opinions', 'projects', 'progress', 'people', 'inbox']
const detailRoutes = ['orders', 'reviews', 'progress', 'lists', 'inbox']
$('.skip').onclick = (e) => {
  e.preventDefault()
  $('#content').focus()
}
const workbench = $('#workbench')
const menuButton = $('[data-action=menu]')
const rail = $('#rail')
const narrow = matchMedia('(max-width: 820px)')
let railCollapsed = false
try { railCollapsed = localStorage.getItem('rail-collapsed') === 'true' } catch {}
workbench.classList.toggle('rail-collapsed', railCollapsed)
function revealCurrentLink() {
  if (!narrow.matches) $('a[aria-current]', rail)?.scrollIntoView({ block: 'nearest' })
}
function sidebar() {
  const u = state.user
  const selected = state.parent || state.route
  const jobNames = [...new Set(u.roles.map((r) => roles[r.role_code]).filter(Boolean))]
  rail.innerHTML = `<div class="brand"><img src="/web/logo.svg" width="36" alt=""><span class="brandLabel">安全监管</span>${tool('closeMenu', '收起导航', 'x')}</div>
    <nav aria-label="业务导航">${Object.entries(u.account_level === 0 ? operationsGroups : groups)
      .map(([name, keys]) => [name, keys.filter((key) => can(key))])
      .filter(([, keys]) => keys.length)
      .map(([name, keys]) => `<section><h2>${name}</h2>${keys.map((k) => `<a href="#${k}" aria-label="${esc(views[k][0])}" title="${esc(views[k][0])}" ${k === selected ? 'aria-current="page"' : ''}>${icon(views[k][1], 21)}<span class="navLabel">${views[k][0]}</span>${k === 'guard-alerts' ? '<span id="guardCount" hidden></span>' : ''}</a>`).join('')}</section>`)
      .join('')}</nav>
    <button class="profile" data-action="account" aria-label="${esc(u.real_name)}，当前账号" title="${esc(u.real_name)}，当前账号"><span class="avatar" aria-hidden="true">${esc(u.real_name.slice(0, 1))}</span><span class="profileLabel">${esc(u.real_name)}<small>${esc(jobNames.length === 1 ? jobNames[0] : [u.role_type, levels[u.account_level]].filter(Boolean).join(' · '))}</small></span>${icon('chevrons-up-down', 16)}</button>`
  revealCurrentLink()
}
function updateMenuButton() {
  // Keep one control in keyboard order, next to the rail or in the mobile header.
  if (narrow.matches) {
    const title = $('#head .headTitle')
    if (title && menuButton.parentElement !== title) title.prepend(menuButton)
  } else if (menuButton.parentElement !== workbench) rail.before(menuButton)
  const expanded = narrow.matches ? rail.classList.contains('open') : !railCollapsed
  const label = expanded ? '收起导航' : '展开导航'
  menuButton.setAttribute('aria-label', label)
  menuButton.title = label
  menuButton.setAttribute('aria-expanded', String(expanded))
  menuButton.innerHTML = narrow.matches ? icon('menu', 20) : icon(expanded ? 'chevron-left' : 'chevron-right', 18)
}
function menu(open) {
  open = narrow.matches && open
  const closing = !open && !$('#shade').hidden
  rail.classList.toggle('open', open)
  $('#shade').hidden = !open
  $('#content').inert = narrow.matches && open
  updateMenuButton()
  if (closing && narrow.matches) menuButton.focus()
  if (open) ($('#rail a') || $('#rail .profile')).focus()
}
narrow.addEventListener('change', () => {
  menu(false)
  revealCurrentLink()
})
actions.menu = () => {
  if (narrow.matches) return menu(!rail.classList.contains('open'))
  railCollapsed = !railCollapsed
  // Animate only explicit toggles, never initial layout or breakpoint changes.
  workbench.classList.add('rail-moving')
  workbench.classList.toggle('rail-collapsed', railCollapsed)
  const resizing = () => rail.getAnimations().find((item) => item.transitionProperty === 'width')
  const resize = resizing()
  const finish = () => {
    // An interrupted transition may already be running in the opposite direction.
    if (resizing()) return
    workbench.classList.remove('rail-moving')
    revealCurrentLink()
  }
  if (resize) resize.finished.then(finish, finish)
  else finish()
  try { localStorage.setItem('rail-collapsed', String(railCollapsed)) } catch {}
  updateMenuButton()
}
actions.closeMenu = () => menu(false)
$('#shade').onclick = () => menu(false)
$('#rail').onclick = (e) => {
  if (e.target.closest('a,button')) menu(false)
  const link = e.target.closest('a[aria-current="page"]')
  if (link && link.hash === location.hash && groups.数据总览.includes(state.route)
      && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
    e.preventDefault()
    reload()
  }
}
window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('#shade').hidden) menu(false)
  if (e.key === 'Tab' && narrow.matches && !$('#shade').hidden) {
    const controls = [...$('#rail').querySelectorAll('a,button')]
    const first = controls[0], last = controls.at(-1)
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault()
      last.focus()
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault()
      first.focus()
    }
  }
})
actions.setPassword = (_, b) => {
  b.closest('dialog').close()
  dialog('设置登录密码', passwords(), async (v) => {
    checkPassword(v)
    await api('/auth/password', { password: v.password })
    state.user.has_password = true
    dialog('已设置密码', '下次可以使用用户名和密码登录，原个人令牌仍可使用。')
  })
}
actions.account = () => {
  const u = state.user
  if (!u) return
  dialog(
    '当前账号',
    info({
      姓名: u.real_name,
      用户名: u.username,
      手机号码: u.phone,
      单位名称: u.org_name,
      统一社会信用代码: u.credit_code,
      角色类型: u.role_type,
      账号类型: levels[u.account_level],
      注册日期: u.crate_date,
      最近登录: u.login_date,
      权限范围: u.account_level === 0 ? '系统运维、账号管理与服务配置' : u.account_level === 1 && u.role_type === '住建局' ? '项目监管、全域设备管理、巡检与流程查看' : null,
      项目岗位:
        u.account_level === 0 || (u.account_level === 1 && u.role_type === '住建局')
          ? null
          : u.roles.map((r) => projectName(r) + ' · ' + roles[r.role_code]).join('，') || '暂无授权',
    }) +
      (can('people') ? btn('managePeople', '单位与人员', 'users') : '') +
      (!document.body.dataset.demo && !u.has_password ? btn('setPassword', '设置登录密码', 'lock-keyhole') : '') +
      btn('logout', '退出登录', 'log-out', 'danger'),
  )
}
actions.managePeople = () => go('people')
actions.logout = async () => {
  const token = sessionStorage.getItem('auth')
  sessionStorage.removeItem('auth')
  hideWorkbench()
  await api('/auth/logout', {}, 'POST', token).catch(() => {})
  location.replace('/')
}
actions.back = (value) => go(value)
let unreadCount = 0
function setUnreadCount(count) {
  unreadCount = count
  const entry = $('#headInbox')
  if (!entry) return
  entry.setAttribute('aria-label', count ? `消息中心，${count} 条未读` : '消息中心')
  $('#unread').textContent = count > 99 ? '99+' : count || ''
}
function header(title, buttons = '') {
  const parent = state.id ? state.parent : null
  document.title = title + ' · 安全监管'
  const head = $('#head')
  head.classList.toggle('hasInbox', can('inbox'))
  head.innerHTML = `<div class="row headTitle">${parent ? tool('back', '返回' + views[parent][0], 'chevron-left', parent) : ''}<h1>${esc(title)}</h1></div>
    <div class="row headActions">${buttons}</div>${can('inbox') ? `<a id="headInbox" class="button tool" href="#inbox" title="消息中心"${state.route === 'inbox' ? ' aria-current="page"' : ''}>${icon('bell', 20)}<span id="unread" aria-hidden="true"></span></a>` : ''}`
  updateMenuButton()
  setUnreadCount(unreadCount)
}
let cleanup
let redirectingToLogin = false
function hideWorkbench() {
  state.user = null
  unreadCount = 0
  state.version++
  cleanup?.()
  cleanup = undefined
  document.querySelectorAll('dialog').forEach((dialog) => dialog.close())
  workbench.hidden = true
}

function requestLogin() {
  if (redirectingToLogin) return
  redirectingToLogin = true
  hideWorkbench()
  const query = new URLSearchParams()
  if (location.hash) query.set('next', location.hash)
  location.replace(location.hash ? '/?' + query : '/')
}

async function render(reset, refreshIdentity = true) {
  if (!state.user) return
  cleanup?.()
  document.querySelectorAll('dialog').forEach((d) => d.close())
  menu(false)
  if (reset) window.scrollTo(0, 0)
  const [key, raw] = location.hash.slice(1).split('/')
  const version = ++state.version
  const active = () => version === state.version
  const page = $('#page')
  // 身份和目标页面加载期间，不保留上一项目的编辑、发起等操作。
  $('#head .headActions')?.replaceChildren()
  page.innerHTML = loading
  let title = '工作台'
  try {
    if (refreshIdentity) {
      const updated = await api('/users/me')
      if (!active()) return
      state.user = updated
    }
    const home = homeOrder.find((route) => can(route))
    const legacySms = key === 'inbox' && ['settings', 'sent', 'replies'].includes(raw) && can('sms')
    const selected = legacySms ? 'sms' : Object.hasOwn(views, key) ? key : home
    const previous = state.parent || state.route
    state.route = selected
    state.parent = null
    state.id = ''
    if (selected) {
      const [label, parent] = views[selected]
      title = label
      if (selected === 'detail') {
        state.parent = detailRoutes.includes(previous) && can(previous) ? previous : detailRoutes.find((route) => can(route))
      } else if (Object.hasOwn(views, parent)) state.parent = parent
      if (state.parent || ['orders', 'progress', 'monitor'].includes(selected)) {
        try { state.id = decodeURIComponent(raw || '') } catch {}
      }
    }
    sidebar()
    if (selected !== 'guard') guardBadge(active)
    if (selected !== 'inbox' && can('inbox')) {
      api('/notifications?unread_only=true').then((rows) => {
        if (active()) setUnreadCount(rows.length)
      }).catch(() => {})
    }
    if (!selected) {
      header(title)
      const stateNotice = state.user.permissions
        ? empty('暂无可访问的业务页面', '请联系单位主账号或住建局分配项目岗位。')
        : empty('工作台服务待更新', '请更新后端服务后刷新工作台。', btn('reload', '刷新', 'refresh-cw'), 'circle-alert')
      page.innerHTML = `<section class="panel">${stateNotice}</section>`
      return
    }
    const grant = selected === 'project-create' ? 'create_project' : state.parent || selected
    if (!can(grant, selected === 'project' ? state.id : undefined)) {
      state.parent = null
      header(state.user.account_level === 0 ? '仅限业务账号访问' : '该页面需要岗位授权')
      page.innerHTML = `<section class="panel">${empty('当前账号无法访问此页面', state.user.account_level === 0 ? '平台管理员仅可使用系统运维功能。' : '请在导航中选择已授权的业务。', home ? btn('back', '返回工作台', '', 'primary', home) : '', 'lock-keyhole')}</section>`
      return
    }
    header(title)
    const view = views[selected][2]
    const result = await view({
      page,
      active,
      header: (...args) => {
        if (active()) header(...args)
      },
      setUnreadCount,
      id: state.id,
    })
    if (active()) cleanup = result
  } catch (e) {
    if (active())
      page.innerHTML = `<section class="panel">${empty('无法加载' + title, e.message, btn('reload', '重新加载', 'refresh-cw'), 'circle-alert')}</section>`
  }
}
window.addEventListener('hashchange', () => render(true))
window.addEventListener('reloadview', () => render(false))
async function enterWorkbench() {
  redirectingToLogin = false
  if (!sessionStorage.getItem('auth')) {
    requestLogin()
    return
  }
  try {
    state.user = await api('/users/me')
  } catch {
    requestLogin()
    return
  }
  workbench.hidden = false
  render(true, false)
}
window.addEventListener('identity', requestLogin)
window.addEventListener('pagehide', hideWorkbench)
window.addEventListener('pageshow', (event) => {
  if (event.persisted) enterWorkbench()
})
enterWorkbench()
if (document.body.dataset.demo) import("/demo/entry.js")
