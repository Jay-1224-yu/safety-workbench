import { $, api, area, busy, check, dialog, empty, esc, field, icon, loading, message, opt,
  select, state, submit, tool, watchUpdates } from './base.js'
import { modelName } from './models.js'

const url = '/operations/guard'
const time = value => value ? new Date(value * 1000).toLocaleString('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Shanghai',
}) : '—'
const jump = (route, name, symbol = 'chevron-right') =>
  `<a class="button link" href="#${route}">${name}${icon(symbol, 16)}</a>`
const chip = (symbol, label, color = '') =>
  `<span class="status ${color}">${icon(symbol, 16)}${esc(label)}</span>`
const refresh = () => tool('reload', '刷新', 'refresh-cw')
const usage = ({usage: u, policy}) => {
  const failed = u.failed ? `（含失败 ${u.failed} 次）` : ''
  return `<span>今日已调用 ${esc(u.calls)} / ${esc(policy.daily_limit)} 次${esc(failed)}</span> <span>已预留 ¥${(u.reserved / 100).toFixed(2)}</span>`
}
const logs = list => list.length ? list.map(row =>
  `<div class="guardLog"><time>${time(row.at)}</time><span>${esc(row.message)}</span>
  <small>${row.actor ? '管理员 #' + row.actor : '系统'}</small></div>`).join('') : empty('暂无守护事件')
const pendingLabel = n => {
  const badge = $('#guardCount')
  if (badge) {
    badge.textContent = n || ''
    badge.hidden = !n
    badge.closest('a').setAttribute('aria-label', n ? '告警中心，' + n + ' 条待确认' : '告警中心')
  }
}
export function guardBadge(active) {
  if (state.user?.account_level !== 0) return
  if ($('#guardCount')) api(url).then(data => { if (active()) pendingLabel(data.pending) }).catch(() => {})
}
function health(data) {
  const counts = {ok: 0, bad: 0, unknown: 0}
  const values = Object.entries(data.names).map(([key, name]) => {
    const item = data.checks.find(c => c.key === key)
    const state = data.stale ? 'unknown' : item?.state || 'unknown'
    counts[state]++
    const tag = state === 'ok' ? chip('circle-check', '正常', 'green') :
      state === 'bad' ? chip('circle-alert', item.streak >= data.policy.threshold ? '异常' : '待复查', 'amber') :
      chip('clock-3', data.stale ? '待采集' : '暂无数据', 'muted')
    return {key, name, state, tag, detail: item?.detail || '等待首次检测'}
  })
  const elapsed = Math.max(0, data.now - data.started)
  const uptime = data.started && !data.stale ? `已运行 ${Math.floor(elapsed / 3600)} 小时 ${Math.floor(elapsed / 60) % 60} 分钟` : '请检查本机守护进程'
  const heading = data.stale ? '等待守护进程上报' : counts.bad ? `${counts.bad} 项需要关注` :
    data.active ? '有告警待复查' : '守护运行中'
  const resources = values.filter(item => ['cpu', 'memory', 'disk'].includes(item.key))
  const services = values.filter(item => !resources.includes(item))
  return `<section class="panel padded guardSummary">
    <div class="split wrap">
      <div class="row">${icon('shield-check', 34)}<div><h2>${heading}</h2>
        <p class="muted">${uptime} · 每 ${data.policy.interval} 秒检测</p></div></div>
      ${jump('guard-alerts', data.pending ? data.pending + ' 条待确认' : '查看告警')}
    </div>
    <div class="guardCounts">${chip('circle-check',counts.ok + ' 项正常','green')}
      ${chip('circle-alert',counts.bad + ' 项异常或待复查',counts.bad ? 'amber' : 'muted')}
      ${chip('clock-3',counts.unknown + ' 项暂无数据','muted')}</div>
    ${data.throttled ? '<p class="amber">已临时降低巡检并发，逐台处理设备。</p>' : ''}
  </section>
  <div class="split wrap guardTitle"><h2>服务监测</h2><small>最近采集 ${time(data.last)}</small></div>
  <section class="panel guardResult">${services.map(item =>
    `<div class="guardItem"><b>${esc(item.name)}</b><span class="muted">${esc(item.detail)}</span>${item.tag}</div>`).join('')}</section>
  <div class="split wrap guardTitle"><h2>主机资源</h2>${jump('guard-policy','调整阈值')}</div>
  <section class="panel guardResources">${resources.map(item => {
    const value = Number(item.detail.match(/([\d.]+)%/)?.[1])
    return `<div><div class="split"><b>${item.name}</b>${item.tag}</div>
      <progress aria-label="${item.name}${item.key === 'disk' ? '剩余空间' : '使用率'}" max="100" value="${Number.isFinite(value) ? value : 0}" class="${item.state}"></progress>
      <small>${esc(item.detail)} · 阈值 ${data.policy[item.key]}%</small></div>`
  }).join('')}</section>
  <div class="split wrap guardTitle"><h2>近期事件</h2>${jump('guard-log','系统日志')}</div>
  <section class="panel guardResult">${logs(data.recent)}</section>`
}

async function guard({page, header, active}) {
  header('系统守护', jump('guard-policy', '守护策略', 'sliders-horizontal') + refresh())
  let interval = 30000
  async function draw(available) {
    const data = await api(url)
    if (!available()) return
    pendingLabel(data.pending)
    interval = data.policy.interval * 1000
    page.innerHTML = health(data)
  }
  await draw(active)
  if (active()) return watchUpdates(active, () => interval, draw, error => message(error.message, page))
}

function pager(root, current, more, load) {
  if (current === 1 && !more) return
  root.insertAdjacentHTML('beforeend', `<div class="row notePager"><button aria-label="上一页" ${current === 1 ? 'disabled' : ''}>${icon('chevron-left')}</button>
    第 ${current} 页<button aria-label="下一页" ${more ? '' : 'disabled'}>${icon('chevron-right')}</button></div>`)
  const [prev,next] = root.querySelectorAll('.notePager button')
  prev.onclick = () => load(current - 1)
  next.onclick = () => load(current + 1)
}

function questionForm(root, data, active, incident = null) {
  const cfg = data.policy
  const hasKey = data.configured[cfg.model]
  root.innerHTML = `<div class="split wrap"><h2>${incident ? '诊断告警' : '询问运行情况'}</h2>
    <span class="muted">${esc(modelName(cfg.model))}</span></div>
    <p class="muted" data-usage aria-live="polite">${usage(data)}</p>
    <small>失败也占用次数和预留预算，实际费用以服务商账单为准。</small>
    ${!hasKey ? '<p class="amber">未读取到运维模型密钥，请检查模型配置或更换运维模型。</p>' : ''}
    <div class="guardConversation" aria-live="polite"></div>
    <div class="row wrap guardExamples">${(incident ? ['可能的原因是什么？','如何安全恢复？'] :
      ['今天有哪些异常？','最近七天模型失败的主要原因是什么？','磁盘还够用多久？']).map(q =>
        `<button type="button" data-question>${q}</button>`).join('')}</div>
    <form>${area('运维问题','question',400,'输入问题，不要填写项目、人员或密钥信息')}
      <div class="split wrap">${select('分析范围','days',opt('1','近 24 小时')+opt('7','近 7 天'))}
      ${submit('发送给 AI')}</div></form>
    <small>发送后将调用外部模型，可能产生费用。仅发送脱敏问题和运维统计，每次独立分析，不执行操作。</small>`
  const form = $('form',root), box = $('textarea',form), result = $('.guardConversation',root)
  function setQuestion(text) {
    box.value = text
    if (incident) box.dispatchEvent(new Event('input', { bubbles: true }))
  }
  if (incident) setQuestion('请分析这条告警的可能原因，给出诊断依据和建议。')
  $('button',form).disabled = !hasKey
  for (const button of root.querySelectorAll('[data-question]')) button.onclick = () => {
    setQuestion(button.textContent)
    if (!incident) form.elements.days.value = /七天|磁盘/.test(box.value) ? '7' : '1'
    box.focus()
  }
  form.onsubmit = e => {
    e.preventDefault()
    e.stopPropagation()
    const question = box.value.trim()
    if (!question) return
    busy($('button',form),async () => {
      const answer = document.createElement('article')
      answer.innerHTML = `<h3>${esc(question)}</h3><p role="status">正在分析运维数据…</p>`
      result.append(answer)
      const pending = {question,days:Number(form.elements.days.value),incident}
      try {
        const response = await api(url + '/ask',pending)
        if (!active()) return
        if (box.value.trim() === question) setQuestion('')
        data.usage = response.usage
        $('[data-usage]',root).innerHTML = usage(data)
        const facts = response.evidence
        answer.innerHTML = `<h3>${esc(question)}</h3><p class="guardAnswer">${esc(response.answer)}</p>
          <details><summary>诊断依据 · ${facts.samples} 次采集</summary><small>${time(facts.first)} 至 ${time(facts.last)}</small>
          ${facts.events.map(c => `<p>${time(c.at)} · ${esc(c.message)}</p>`).join('')}
          ${response.sample.map(c => `<p>${esc(data.names[c.key])} · ${esc(c.detail)}</p>`).join('')}</details>`
      } catch (error) {
        if (!active()) return
        const notice = $('p',answer)
        notice.classList.add('amber')
        notice.textContent = error.message
        // 请求可能在预留前被拒绝，也可能已经计入额度，以服务端记录为准。
        if (error.status === 401 || error.status === 403) return
        const latest = await api(url).catch(() => null)
        if (active()) $('[data-usage]',root).innerHTML = latest
          ? usage(latest) : '暂时无法更新今日用量，请刷新后核对。'
      }
    })
  }
}

function conversationQuestionForm(root, data, active) {
  root.innerHTML = `<div class="guardAskLayout">
    <aside class="guardHistory" aria-label="运维历史会话">
      <div class="guardHistoryHead"><h2>历史会话</h2><button type="button" class="tool" data-guard-history-close title="关闭历史" aria-label="关闭历史">${icon('x', 17)}</button></div>
      <button type="button" class="guardNewChat" data-guard-new>${icon('plus', 16)}新建会话</button>
      <div class="guardHistoryList" data-guard-history-list><p class="loading">正在加载历史会话…</p></div>
    </aside>
    <section class="guardChatMain">
      <div class="guardChatTop"><button type="button" class="tool guardHistoryToggle" data-guard-history-toggle title="历史会话" aria-label="打开历史会话">${icon('panel-left', 17)}</button>
        <h2 data-guard-conversation-title>新会话</h2><span class="muted" data-guard-save>尚未发送</span></div>
      <p class="muted" data-guard-usage aria-live="polite">${usage(data)}</p>
      <div class="guardChatPanelHead"><h2>跟 AI 运维助手对话</h2><p>直接询问本机运行情况、模型调用和告警原因。助手只提供运维分析，不执行命令或业务操作。</p></div>
      <div class="guardConversation" data-guard-messages role="log" aria-live="polite"></div>
      <div class="row wrap guardExamples">${['今天有哪些异常？','最近七天模型失败的主要原因是什么？','磁盘还够用多久？'].map(q => `<button type="button" data-question>${q}</button>`).join('')}</div>
      <form class="guardComposer"><label><span class="visuallyHidden">运维问题</span><textarea name="question" maxlength="400" placeholder="输入问题，不要填写项目、人员或密钥信息"></textarea></label>
        <div class="split wrap"><label>${select('分析范围','days',opt('1','近 24 小时')+opt('7','近 7 天'))}</label>${submit('发送给 AI')}</div></form>
      <small>发送后将调用外部模型，可能产生费用。仅发送脱敏问题和运维统计，每次独立分析，不执行操作。</small>
    </section>
  </div>`
  const list = $('[data-guard-history-list]', root)
  const messages = $('[data-guard-messages]', root)
  const form = $('.guardComposer', root)
  const box = $('[name=question]', form)
  const title = $('[data-guard-conversation-title]', root)
  const save = $('[data-guard-save]', root)
  const usageEl = $('[data-guard-usage]', root)
  const sendButton = $('button[type=submit]', form)
  const mobile = window.matchMedia('(max-width: 720px)')
  let current = null
  let conversations = []

  function renderHistory() {
    list.innerHTML = conversations.length ? conversations.map(item =>
      `<button type="button" class="guardHistoryItem${current?.id === item.id ? ' active' : ''}" data-guard-open="${item.id}">
        <strong>${esc(item.title)}</strong><small>${time(item.updated_at)}</small></button>`).join('') : '<p class="guardHistoryEmpty">还没有历史会话</p>'
  }
  function renderMessages(items) {
    messages.innerHTML = items.map(item => `<article class="guardMessage ${item.role === 'user' ? 'user' : 'assistant'}" aria-label="${item.role === 'user' ? '用户消息' : '模型回答'}">
      <p>${esc(item.content)}</p>
    </article>`).join('')
    messages.scrollTop = messages.scrollHeight
  }
  async function loadHistory() {
    const data = await api(url + '/conversations')
    conversations = data.items || []
    renderHistory()
    if (conversations.length) await openConversation(conversations[0].id)
    else await createConversation()
  }
  async function createConversation() {
    const created = await api(url + '/conversations', { title: '新会话' })
    current = created
    conversations = [created, ...conversations]
    renderHistory(); renderMessages([])
    title.textContent = created.title; save.textContent = '尚未发送'
    sendButton.disabled = false
    if (mobile.matches) root.classList.remove('guardHistoryOpen')
    box.focus()
  }
  async function openConversation(id) {
    const data = await api(url + '/conversations/' + id + '/messages')
    current = data.conversation
    title.textContent = current.title
    save.textContent = data.items?.length ? '已自动保存' : '尚未发送'
    sendButton.disabled = false
    renderMessages(data.items || []); renderHistory()
    if (mobile.matches) root.classList.remove('guardHistoryOpen')
  }
  for (const button of root.querySelectorAll('[data-question]')) button.onclick = () => { box.value = button.textContent; box.focus() }
  root.onclick = event => {
    const open = event.target.closest('[data-guard-open]')
    if (open) { openConversation(Number(open.dataset.guardOpen)); return }
    if (event.target.closest('[data-guard-new]')) { createConversation(); return }
    if (event.target.closest('[data-guard-history-toggle]')) { root.classList.toggle('guardHistoryOpen'); return }
    if (event.target.closest('[data-guard-history-close]')) root.classList.remove('guardHistoryOpen')
  }
  form.onsubmit = event => {
    event.preventDefault()
    const question = box.value.trim()
    if (!question || !current) return
    busy($('button[type=submit]', form), async () => {
      messages.insertAdjacentHTML('beforeend', `<article class="guardMessage user" aria-label="用户消息"><p>${esc(question)}</p></article>`)
      messages.scrollTop = messages.scrollHeight
      const response = await api(url + '/conversations/' + current.id + '/messages', {
        question, days: Number(form.elements.days.value), incident: null,
      })
      messages.insertAdjacentHTML('beforeend', `<article class="guardMessage assistant" aria-label="模型回答"><p>${esc(response.answer.answer)}</p></article>`)
      messages.scrollTop = messages.scrollHeight
      box.value = ''
      data.usage = response.answer.usage
      usageEl.innerHTML = usage(data)
      save.textContent = '已自动保存'
      const item = conversations.find(entry => entry.id === current.id)
      if (item) { item.updated_at = Math.floor(Date.now() / 1000); renderHistory() }
    })
  }
  loadHistory().catch(error => { list.innerHTML = `<p class="amber">${esc(error.message)}</p>` })
}

async function assistant({page,header,active}) {
  header('AI 运维助手',jump('guard-policy','守护策略','sliders-horizontal'))
  const data = await api(url)
  if (!active()) return
  page.innerHTML = '<section class="panel padded guardAsk"></section>'
  conversationQuestionForm($('.guardAsk',page),data,active)
}

async function alerts({page,active,header}) {
  header('告警中心',refresh())
  let filter='open', version=0
  page.innerHTML = `<div class="split wrap guardFilters"><div class="seg" aria-label="告警状态">
    ${Object.entries({open:'未恢复',pending:'待确认',done:'已恢复',all:'全部'}).map(([key,label]) =>
      `<button data-state="${key}" aria-pressed="${key==='open'}">${label}</button>`).join('')}</div>
    <button data-ack disabled>批量确认</button></div><div class="guardList"></div>`
  const list = $('.guardList',page), batch = $('[data-ack]',page)
  async function load(current=1) {
    const request = ++version
    list.innerHTML = loading
    batch.disabled = true
    let data
    try { data = await api(url+'/incidents?state='+filter+'&page='+current) }
    catch(error) {
      if (active() && request===version) list.innerHTML = empty('无法加载告警',error.message)
      return
    }
    if (!active() || request!==version) return
    const rows = data.items
    const selected = () => [...list.querySelectorAll('input:checked')].map(i=>Number(i.value))
    list.innerHTML = `<section class="panel guardResult">${rows.length ? rows.map(item => {
      const pending = !item.acknowledged && !item.closed
      return `<article class="guardIncident"><div class="split wrap"><label class="check">
        ${pending ? `<input type="checkbox" value="${item.id}" aria-label="选择告警 ${item.id}">` : ''}
        <b>${esc(data.names[item.key])}</b></label>
        ${item.closed ? chip('circle-check','已恢复','green') : chip('circle-alert',pending ? '待确认' : '已确认，未恢复','amber')}</div>
        <p>${esc(item.detail)}</p><small>发现于 ${time(item.opened)}${item.closed ? ' · 恢复于 '+time(item.closed) : ''}</small>
        ${item.diagnosis ? `<details><summary>查看诊断 · ${esc(modelName(item.model))}</summary><p class="guardAnswer">${esc(item.diagnosis)}</p></details>` : ''}
        <div class="row wrap">${pending ? `<button data-one="${item.id}">确认告警</button>` : ''}
          <button class="link" data-diagnose="${item.id}">${icon('activity')}AI 诊断</button></div></article>`
    }).join('') : empty('没有符合条件的告警','异常达到策略阈值后会出现在这里。','','circle-check')}</section>`
    function confirm(ids) {
      dialog('确认告警',`<p>确认已查看 ${ids.length} 条告警。系统会继续监测，检测到恢复后自动关闭。</p>`,async()=>{
        await api(url+'/ack',{ids})
        if (active()) { guardBadge(active); await load() }
      },'确认已查看')
    }
    batch.onclick = () => confirm(selected())
    list.onchange = () => {batch.disabled = !selected().length; batch.textContent = '批量确认' + (selected().length ? ' ('+selected().length+')' : '')}
    batch.textContent='批量确认'
    for (const b of list.querySelectorAll('[data-one]')) b.onclick=()=>confirm([Number(b.dataset.one)])
    for (const b of list.querySelectorAll('[data-diagnose]')) b.onclick=()=>busy(b,async()=>{
      const status=await api(url)
      if (!active()) return
      const item=rows.find(row=>row.id===Number(b.dataset.diagnose))
      const d=dialog(data.names[item.key],`<p>${esc(item.detail)}</p><div class="guardAsk"></div>`)
      const shell = $('form',d)
      shell.replaceWith($('.body',shell))
      questionForm($('.guardAsk',d),status,()=>active() && d.open,item.id)
      d.addEventListener('close',()=>{if(active())load(current)})
    })
    pager(list,current,data.more,load)
  }
  const buttons=page.querySelectorAll('[data-state]')
  for (const b of buttons) b.onclick=()=>{
    filter=b.dataset.state
    for(const other of buttons)other.setAttribute('aria-pressed',other===b)
    load()
  }
  await load()
}

async function policy({page,active}) {
  const data = await api(url)
  if (!active()) return
  const cfg = data.policy
  const numeric = (label, key, min, max) => field(label,key,cfg[key],`required min="${min}" max="${max}" step="1"`,'number')
  const toggle = (key,label) => check(label,key,cfg[key])
  page.innerHTML = `<form class="guardSettings">
    <section class="panel padded"><h2>本地自动守护</h2>
      <p class="muted">服务退出后自动拉起，重启次数到达上限后等待冷却。工作台持续无响应时，仅重启本机托管且空闲的服务。</p>
      <div class="fields">
        ${numeric('检测间隔（秒）','interval',15,300)}
        ${numeric('连续异常次数','threshold',1,10)}
        ${numeric('10 分钟内最多重启次数','restarts',1,5)}
        ${numeric('单批执行时长（分钟）','minutes',5,1440)}
        ${numeric('待完成设备数','backlog',1,50000)}
        ${numeric('CPU 使用率上限（%）','cpu',50,100)}
        ${numeric('内存使用率上限（%）','memory',50,100)}
        ${numeric('磁盘剩余空间下限（%）','disk',2,40)}
      </div>
      ${toggle('restart_hung','持续无响应时重启空闲服务')}
      ${toggle('throttle','CPU、内存或模型持续异常时，巡检并发临时降为 1')}
    </section>
    <section class="panel padded"><h2>运维模型与用量</h2>
      <p class="muted"><span data-usage>${usage(data)}</span>。运维模型独立于巡检模型，手动提问和自动分析共用额度。</p>
      <div class="fields">
        ${select('运维模型','model',Object.entries(data.configured).map(([id,ready]) =>
          opt(id,modelName(id)+(ready?'':' · 未配置密钥'),cfg.model===id)).join(''))}
        ${numeric('每日调用上限（次）','daily_limit',0,100)}
        ${numeric('每日预估预算（分）','budget_fen',0,10000)}
        ${numeric('每次预留（分）','per_call_fen',1,10000)}
      </div>
      <small>调用前按固定金额预留，失败也占用额度。北京时间零点重置，实际费用以服务商账单为准。每日上限设为 0 可停用调用。</small>
      ${toggle('auto_ai','新告警自动调用模型诊断')}
      ${toggle('daily_ai','自动为本地日报生成 AI 分析')}
    </section>
    <section class="panel padded"><h2>告警通知</h2>
      <p class="muted">默认只在告警中心提醒。短信发送至启用策略的管理员登记手机号，10 分钟内最多发送一次。</p>
      ${toggle('sms','同时发送告警短信，可能产生费用')}
      ${field('已审核的普通短信模板','sms_template',cfg.sms_template,'placeholder="SMS_…" pattern="SMS_[0-9]{1,24}"')}
      <small>模板需包含变量 count（新增告警数）。号码认证通道不支持运维短信。</small>
    </section>
    <div class="row wrap">${submit('保存守护策略')}<span role="status" class="muted">版本 ${cfg.revision}</span></div>
  </form>`
  const form=$('form',page)
  form.onsubmit=e=>{
    e.preventDefault()
    const next={...cfg}
    for (const key of Object.keys(cfg)) {
      const input=form.elements.namedItem(key)
      if (input) next[key]=input.type==='checkbox' ? input.checked : input.type==='number' ? input.valueAsNumber : input.value
    }
    async function save() {
      const saved=await api(url+'/policy',next,'PUT')
      if (!active()) return
      Object.assign(cfg,saved)
      $('[data-usage]',form).innerHTML=usage(data)
      $('.notice',page)?.remove()
      $('[role=status]',form).textContent='已保存 · 版本 '+cfg.revision+'，下次检测时生效'
    }
    if (next.auto_ai || next.daily_ai || next.sms || next.model!==cfg.model) {
      dialog('确认守护策略',`<p>运维模型为 ${esc(modelName(next.model))}。</p>
        ${next.auto_ai || next.daily_ai ? '<p>自动分析将向模型服务发送运维统计，可能产生费用。</p>' : ''}
        ${next.sms ? '<p>告警短信将发送至当前管理员的登记手机号，可能产生费用。</p>' : ''}`,save,'确认保存')
    } else busy(e.submitter,save)
  }
}

async function journal({page,active,header}) {
  header('系统日志',refresh())
  async function load(n) {
    page.innerHTML=loading
    try {
      const data=await api(url+'/journal?page='+n)
      if (!active()) return
      page.innerHTML=`<section class="panel guardResult">${logs(data.items)}</section>`
      pager(page,n,data.more,load)
    } catch(error) {
      if (active()) page.innerHTML=empty('无法加载系统日志',error.message)
    }
  }
  await load(1)
}

function reportBody(s,names) {
  if (!s.samples) return empty('暂无监测记录','守护进程采集数据后即可查看报告。')
  const vision = {ok:'成功',limit:'限流或额度不足',config:'配置异常',timeout:'超时',error:'其他错误'}
  const details = [
    ['采集时间',time(s.first)+' 至 '+time(s.last)],['采集次数',s.samples],
    ['平台响应失败',s.web_failures+' 次'],['数据库检测失败',s.db_failures+' 次'],
    ['自动重启',s.restarts+' 次'],['告警恢复',s.recoveries+' 次'],
    ['CPU 峰值',s.peak_cpu+'%'],['内存峰值',s.peak_memory+'%'],
    ['磁盘最低剩余',s.min_disk+'%'],['待完成设备峰值',s.max_backlog??'暂无数据'],
    ['运维 AI 调用',s.ai_calls+' 次'+(s.ai_failed ? `（含失败 ${s.ai_failed} 次）` : '')],
    ['磁盘预计可用',s.disk_days===null?'需至少 24 小时记录且空间有净消耗':'约 '+s.disk_days+' 天，按区间净消耗估算'],
  ]
  return `<div class="guardFacts">${details.map(([k,v])=>`<div><span class="muted">${k}</span><b>${esc(v)}</b></div>`).join('')}</div>
    <h3>新增告警</h3><p>${s.alerts.map(r=>esc(names[r.key])+' '+r.n+' 次').join('，')||'无新增告警'}</p>
    <h3>巡检与复核模型</h3><p>${s.vision.map(r=>esc(modelName(r.model))+' · '+esc(vision[r.result])+' '+r.n+' 次').join('，')||'暂无模型调用记录'}</p>`
}

async function reports({page,active,header}) {
  header('运维报告',refresh())
  page.innerHTML=`<div class="seg guardFilters"><button data-days="1" aria-pressed="true">今天</button>
    <button data-days="7" aria-pressed="false">近 7 天</button></div><div class="guardList"></div>`
  const list=$('.guardList',page)
  let version=0
  async function draw(days) {
    const request=++version
    list.innerHTML=loading
    try {
      const data=await api(url+'/reports?days='+days)
      if (!active() || request!==version) return
      list.innerHTML=`<section class="panel padded guardReport">${reportBody(data.summary,data.names)}</section>
        <div class="split wrap guardTitle"><h2>历史日报</h2><small>北京时间零点后自动生成</small></div>
        <section class="panel guardResult">${data.archive.map(r=>`<details class="guardReport"><summary>${esc(r.day)} · ${r.content.samples} 次采集</summary>
          ${reportBody(r.content,data.names)}${r.analysis ? '<h3>AI 分析</h3><p class="guardAnswer">'+esc(r.analysis)+'</p>':''}</details>`).join('')||empty('暂无历史日报')}</section>`
    } catch(error) {
      if (active() && request===version) list.innerHTML=empty('无法获取报告',error.message)
    }
  }
  const controls=page.querySelectorAll('[data-days]')
  for (const button of controls) button.onclick=()=>{
    for (const other of controls) other.setAttribute('aria-pressed',other===button)
    draw(button.dataset.days)
  }
  await draw('1')
}

export const guardViews = {
  guard:['系统守护','shield-check',guard],
  'guard-assistant':['AI 运维助手','activity',assistant],
  'guard-alerts':['告警中心','bell',alerts],
  'guard-reports':['运维报告','file-text',reports],
  'guard-policy':['守护策略','sliders-horizontal',policy],
  'guard-log':['系统日志','clipboard-list',journal],
}
