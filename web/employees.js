import { $, api, busy, check, date, dialog, empty, esc, field, icon, info, loading, message, opt, path,
  projectLabels, select, state, tool } from './base.js'
import { trendChart } from './drafts.js'

const base = '/ai/de'
const symbols = { 'DE-01': 'scan-line', 'DE-02': 'scan-eye', 'DE-03': 'folder-open',
  'DE-04': 'bell', 'DE-05': 'send', 'DE-06': 'file-spreadsheet', 'DE-07': 'circle-help' }
const states = { active: '值班', rest: '休息', disabled: '停用' }
const decisions = { accepted: '已采纳', modified: '修改后采纳', rejected: '已驳回' }
const tabs = { roster: '岗位名册', inbox: '待我确认', runs: '工作台账' }
const percent = value => value == null ? '—' : value + '%'
const level = r => r.level === 'L0' ? 'L0 只读' : 'L1 起草'
const pending = r => r.output_type === 'pending_confirm' && !r.human_action
const status = r => r.result.model?.replaced_by ? '已重试' :
  decisions[r.human_action] || (r.stale ? '需重新核对' : pending(r) ? '待确认' : '只读结果')
const mark = r => `<span class="deIcon">${icon(symbols[r.code], 21)}</span>`
const hint = '岗位建议需要人工核对。你也可以在对话里说出项目名称，确认后由数字巡检员发起巡检。'

function employeeChat() {
  const demo = document.body.dataset.demo === '1'
  const demoPrompts = [
    ['查临边防护条款', '晴川科创中心二期的临边防护有哪些规范要求？'],
    ['查看项目概况', '介绍一下晴川科创中心二期的项目概况'],
    ['安排巡检顺序', '今天应该优先巡检哪个项目？'],
    ['查洞口防护条款', '晴川科创中心二期的洞口防护有哪些规范要求？'],
  ]
  return `<section class="deChatPanel panel" aria-labelledby="deChatTitle" data-chat-panel>
    <aside class="deChatHistory" data-chat-history aria-label="历史会话">
      <div class="deHistoryHead">
        <h2>历史会话</h2>
        <button type="button" class="tool deHistoryCollapse" data-history-collapse title="收起历史" aria-label="收起历史">${icon('panel-left', 18)}</button>
        <button type="button" class="tool deHistoryClose" data-history-close title="关闭历史" aria-label="关闭历史">${icon('x', 18)}</button>
      </div>
      <button type="button" class="deNewChat" data-chat-new>${icon('plus', 17)}<span>新建会话</span></button>
      <label class="deHistorySearch"><span class="visuallyHidden">搜索历史会话</span>${icon('search', 16)}<input type="search" data-history-search placeholder="搜索标题或消息" autocomplete="off"></label>
      <p class="deHistorySearchError" data-history-search-error role="alert" hidden></p>
      <div class="deHistoryBody" data-history-list aria-live="polite"></div>
    </aside>
    <button type="button" class="deHistoryShade" data-history-close tabindex="-1" aria-label="关闭历史会话" hidden></button>
    <div class="deChatMain">
      <div class="deChatTop">
        <div class="deChatTopTitle">
          <button type="button" class="tool deHistoryToggle" data-history-toggle title="历史会话" aria-label="打开历史会话" aria-expanded="false">${icon('panel-left', 18)}</button>
          <strong data-chat-title title="新会话">新会话</strong>
        </div>
        <span class="deSaveState" data-save-state role="status" aria-live="polite"></span>
      </div>
      <div class="deChatPanelHead">
        <div>
          <h2 id="deChatTitle">跟数字员工说话</h2>
          <p>${demo ? '选择下方问题，查找项目资料、核对依据或起草巡检计划。' : '可以询问优先巡检的项目、逾期整改或负责人安排。数字员工会追问缺少的信息，发起巡检前会请你确认。'}</p>
        </div>
      </div>
      <div class="deChatNotice" data-chat-notice role="alert" hidden></div>
      <div class="deChatStream">
        <button type="button" class="deStreamMore" data-load-before hidden>加载更早消息</button>
        <div class="deChatMessages deInlineMessages" data-inline-messages role="log" aria-live="polite" aria-relevant="additions text"></div>
        <div class="deStreamFoot" data-stream-foot hidden>
          <button type="button" class="deStreamMore" data-load-after>加载更新消息</button>
          <button type="button" class="deStreamMore deGoLatest" data-go-latest>回到最新</button>
        </div>
        <button type="button" class="deNewMessage" data-new-message hidden>有新消息</button>
      </div>
      <div class="deQuickPrompts" aria-label="快捷提问">
        ${demo ? demoPrompts.map(([label, query]) => `<button type="button" data-chat-prompt="${esc(query)}">${esc(label)}</button>`).join('') : `<button type="button" data-chat-prompt="安全帽怎么佩戴">安全帽怎么佩戴</button>
        <button type="button" data-chat-prompt="安全带怎么正确系挂">安全带怎么正确系挂</button>
        <button type="button" data-chat-prompt="脚手架有哪些规范要求">脚手架有哪些规范要求</button>
        <button type="button" data-chat-prompt="临时用电为什么要检查门锁">临时用电为什么要检查门锁</button>
        <button type="button" data-chat-prompt="基坑临边防护怎么做">基坑临边防护怎么做</button>`}
      </div>
      <form class="deChatComposer deInlineComposer" data-inline-composer>
        <label><span class="visuallyHidden">告诉数字员工要做什么</span><input name="message" required placeholder="${demo ? '输入问题，回车发送' : '输入问题，回车发送或按麦克风说话'}"></label>
        <button type="button" class="deVoiceButton" data-voice title="按麦克风说话" aria-label="按麦克风说话">${icon('mic', 17)}<span>说话</span></button>
        <button type="submit" class="primary deSendButton" data-inline-send disabled>发送</button>
      </form>
      <div class="deComposeMeta"><span class="deComposeCount" data-compose-count aria-live="polite">0/${MAX_CHAT_LENGTH}</span><span>支持项目、巡检、整改和规范问答</span></div>
      <p class="deComposeError" data-compose-error role="alert" hidden></p>
      <div class="deReadAloud"><button type="button" class="deReadToggle" data-read-aloud aria-pressed="false">${icon('volume-x', 16)}朗读已关</button><span>语音只是换了个输入方式和朗读，派活、确认、执行的规矩一样。</span></div>
      <p class="deDraftHint">未发送内容仅保留在本次页面，刷新后不会保存。已发送的消息会自动保存到当前账号。</p>
    </div>
  </section>`
}

function chatRoleHead(code, name, confidence = null) {
  if (!code) return ''
  const score = Number(confidence)
  const confidenceText = Number.isFinite(score) && score > 0 && score < 1
    ? `<small class="deChatIntentConfidence">识别置信度 ${Math.round(score * 100)}%</small>` : ''
  return `<div class="deChatRole"><span class="deChatAvatar" aria-hidden="true">${icon(symbols[code] || 'user-round', 17)}</span><span class="deChatRoleName">${esc(name || code)}</span>${confidenceText}</div>`
}

const feedbackLabels = { helpful: '有帮助', irrelevant: '不相关', incomplete: '不完整', incorrect: '不准确' }

function chatFeedback(run) {
  if (!run?.run_id) return ''
  const selected = run.feedback?.feedback_type || run.feedback?.[0]?.feedback_type || ''
  return `<div class="deChatFeedback" data-feedback-run="${esc(run.run_id)}" role="group" aria-label="结果反馈">
    <span>这条结果对你有帮助吗</span>
    ${Object.entries(feedbackLabels).map(([value, label]) =>
      `<button type="button" data-feedback="${value}" class="${selected === value ? 'selected' : ''}" aria-pressed="${selected === value}">${label}</button>`).join('')}
  </div>`
}

function chatReply(result, { content = null, historical = true } = {}) {
  const run = result.run
  const pending = run && run.output_type === 'pending_confirm' && !run.human_action
  const updated = run?.result?.model?.replaced_by
  let chip = ''
  if (run) {
    if (pending) chip = '<span class="deChatStatus amber">待你确认</span>'
    else if (updated) chip = '<span class="deChatStatus muted">已有更新结果</span>'
    else if (run.human_action) chip = `<span class="deChatStatus ${run.human_action === 'rejected' ? 'red' : 'green'}">${esc(decisions[run.human_action] || '')}</span>`
    else if (run.stale) chip = '<span class="deChatStatus amber">需重新核对</span>'
  }
  let html = chatRoleHead(result.code, result.role_name, result.intent_confidence)
  if (run) {
    const body = content ?? run.output ?? ''
    const items = Array.isArray(run.result?.items) ? run.result.items : []
    const overview = run.result?.mode === 'project_overview'
    const topic = run.result?.relevance_topic
    const meta = items.length
      ? `<small class="deChatResultMeta">${overview ? '已读取' : '已关联'} ${items.length} 条${overview ? '项目概况' : '依据'}${topic ? ` · ${esc(topic)}主题` : ''}</small>` : ''
    const emptyGuide = run.code === 'DE-07' && !overview && !items.length
      ? `<div class="deChatFollowups"><span>换个更具体的场景继续问</span>
          <button type="button" data-chat-prompt="房建施工现场安全帽怎么佩戴">安全帽怎么佩戴</button>
          <button type="button" data-chat-prompt="施工现场临时用电有哪些规范要求">临时用电规范</button></div>` : ''
    html += `<section class="deChatResult">
      <div class="deChatResultHead"><strong>${esc(run.result?.title || '工作结果')}</strong>${chip}${meta}</div>
      <p class="deChatBody">${esc(body)}</p>
      <div class="deChatResultActions"><button type="button" data-run="${esc(run.run_id)}">${pending ? '查看并确认' : '查看完整结果'}</button>
        <button type="button" data-chat-copy="${esc(body)}">${icon('copy', 15)}复制结果</button>
        <button type="button" data-chat-speak="${esc(body)}">${icon('volume-2', 15)}朗读</button>
        ${updated ? `<button type="button" data-run="${esc(updated)}">查看更新结果</button>` : ''}</div>
      ${chatFeedback(run)}
      ${emptyGuide}
    </section>`
    if (result.pending_action && result.message) html += `<p class="deChatBody deChatNote">${esc(result.message)}</p>`
  } else if (content ?? result.message) {
    html += `<p class="deChatBody">${esc(content ?? result.message)}</p>`
  }
  if (result.task?.task_id) {
    const task = result.task
    if (task.missing) html += '<p class="deChatHint">原巡检任务已不可查看。</p>'
    else {
      const done = Number(task.success_count || 0) + Number(task.fail_count || 0)
      const tone = task.status === 2 ? 'green' : task.status === 4 ? 'red' : task.status === 3 ? 'amber' : 'muted'
      html += `<div class="deChatTaskState"><span class="deChatStatus ${tone}">${esc(task.status_name || '处理中')}</span><small>已检查 ${esc(done)}/${esc(task.total_count ?? 0)} 台设备，发现 ${esc(task.hazard_count ?? 0)} 项隐患</small></div>`
    }
  }
  if (result.task?.task_id && !result.task.missing) html += `<a class="deChatTask" href="#task/${path(result.task.task_id)}">查看巡检任务，完成后查看隐患</a>`
  if (result.items?.length) {
    html += `<div class="deChatInbox">${result.items.map(item => `<article class="deChatInboxItem">
      <div><small>${esc(item.role_name || '')} · #${esc(item.run_id)}${item.stale ? ' · 需重新核对' : ''}</small>
      <strong>${esc(item.title || '')}</strong><p>${esc(item.summary || '')}</p></div>
      <button type="button" data-run="${esc(item.run_id)}">查看</button></article>`).join('')}</div>`
  }
  if (result.intent_options?.length) {
    const confidence = Number(result.intent_confidence)
    const confidenceText = Number.isFinite(confidence) ? `识别置信度 ${Math.round(confidence * 100)}%` : ''
    html += `<div class="deChatIntentChoices" role="group" aria-label="选择数字员工">
      <div class="deChatIntentHint">${esc(result.message || '请选择要接手的岗位。')}${confidenceText ? ` · ${confidenceText}` : ''}</div>
      ${result.intent_options.map(option => `<button type="button" data-chat-intent="${esc(option.role_name)}" data-intent-query="${esc(result.intent_query || '')}">${icon(symbols[option.code] || 'user-round', 16)}${esc(option.role_name)}</button>`).join('')}
    </div>`
  }
  if (!historical) {
    if (result.projects?.length) {
      const labels = projectLabels(result.projects)
      html += `<div class="deChatChoices" role="group" aria-label="选择项目">${result.projects.map(project =>
        `<button type="button" data-chat-project="${esc(project.project_id)}">${icon('building-2', 16)}${esc(labels.get(project.project_id) || project.project_name || '项目名称未登记')}</button>`).join('')}</div>`
      if (result.project_total > result.projects.length) {
        html += `<small class="deChatHint">共 ${esc(result.project_total)} 个可选项目，也可以直接说出完整项目名称。</small>`
      }
    }
    if (result.options?.length) {
      const groups = new Map()
      for (const option of result.options) {
        const group = option.group || '其他类别'
        if (!groups.has(group)) groups.set(group, [])
        groups.get(group).push(option)
      }
      html += `<div class="deChatCategory">
        <label><span class="visuallyHidden">选择隐患类别</span><select data-chat-category>
          <option value="">请选择隐患类别</option>
          ${[...groups].map(([group, options]) => `<optgroup label="${esc(group)}">${options.map(option =>
            `<option value="${esc(option.value)}">${esc(option.label)}</option>`).join('')}</optgroup>`).join('')}
        </select></label>
        <button type="button" data-chat-category-send>继续</button></div>`
    }
    if (result.pending_action) {
      html += `<div class="deChatActions"><button type="button" class="primary" data-chat-confirm>执行巡检</button>
        <button type="button" data-chat-cancel>取消</button></div>`
    }
  }
  return { html, speak: result.message || run?.result?.summary || content || '' }
}

const MAX_CHAT_LENGTH = 500
const MAX_SEARCH_LENGTH = 100
const codePoints = value => Array.from(String(value ?? '')).length

function storageGet(storage, key) {
  try { return storage.getItem(key) } catch { return null }
}
function storageSet(storage, key, value) {
  try { storage.setItem(key, value) } catch {}
}
function storageRemove(storage, key) {
  try { storage.removeItem(key) } catch {}
}
function requestIdentifier() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  const bytes = new Uint8Array(16)
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes)
  else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256)
  return Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('')
}
function titleProblem(title) {
  const value = String(title ?? '').trim()
  if (!value) return '标题不能为空。'
  if (codePoints(value) > 50) return '标题最多 50 个字。'
  if (/[\u0000-\u001f\u007f-\u009f]/.test(value)) return '标题不能包含换行或控制字符。'
  return ''
}
function highlightText(text, query) {
  const value = String(text ?? '')
  const needle = String(query ?? '')
  if (!needle) return esc(value)
  const pattern = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi')
  let last = 0, match, out = ''
  while ((match = pattern.exec(value))) {
    out += esc(value.slice(last, match.index))
    out += '<mark>' + esc(match[0]) + '</mark>'
    last = match.index + match[0].length
    if (!match[0].length) pattern.lastIndex++
  }
  return out + esc(value.slice(last))
}

function setupEmployeeChat(root, onChanged = () => {}) {
  const panel = $('.deChatPanel', root)
  const historyPanel = $('[data-chat-history]', root)
  const historyList = $('[data-history-list]', root)
  const historySearch = $('[data-history-search]', root)
  const historySearchError = $('[data-history-search-error]', root)
  const historyToggle = $('[data-history-toggle]', root)
  const shade = $('.deHistoryShade', root)
  const messages = $('[data-inline-messages]', root)
  const form = $('[data-inline-composer]', root)
  const input = $('[name=message]', form)
  const send = $('[data-inline-send]', form)
  const voice = $('[data-voice]', form)
  const readToggle = $('[data-read-aloud]', root)
  const composeCount = $('[data-compose-count]', root)
  const titleEl = $('[data-chat-title]', root)
  const saveEl = $('[data-save-state]', root)
  const notice = $('[data-chat-notice]', root)
  const loadBefore = $('[data-load-before]', root)
  const foot = $('[data-stream-foot]', root)
  const loadAfter = $('[data-load-after]', root)
  const goLatest = $('[data-go-latest]', root)
  const newMessage = $('[data-new-message]', root)
  const composeError = $('[data-compose-error]', root)
  const quick = $('.deQuickPrompts', root)
  const mobile = window.matchMedia('(max-width: 1023px)')
  const account = `${state.user?.id ?? 'guest'}:${state.user?.org_id ?? ''}`
  const recentKey = `de-chat-recent:${account}`
  const collapsedKey = `de-chat-collapsed:${account}`
  const selectedKey = `de-chat-selected:${account}`
  const pendingKey = `de-chat-pending:${account}`
  const history = { items: [], next: null, query: '', loaded: false, loading: true, loadingMore: false,
    error: null, moreError: null, seq: 0, searchProblem: '' }
  const drafts = new Map([['new', '']])
  const pendingMap = new Map()
  const view = { token: 0, id: null, title: '新会话', revision: null, contextVersion: null, pending: null,
    activeRequest: null, hasMoreBefore: false, hasMoreAfter: false, first: null, last: null, latest: 0,
    opening: false, lastOutcome: 'new', requestId: null }
  let viewSeq = 0
  let openTicket = 0
  let searchTimer = null
  let noticeRetry = null
  let disposed = false
  let refreshing = false
  let speakRequestId = null
  const abort = new AbortController()
  const listen = (target, type, handler, options = {}) => target.addEventListener(type, handler,
    { ...options, signal: abort.signal })
  const escapeSelector = value => window.CSS?.escape ? CSS.escape(String(value)) : String(value).replace(/["\\]/g, '\\$&')
  const terminalStatuses = new Set(['completed', 'failed', 'cancelled'])
  const waitingStatuses = new Set(['sending', 'unknown', 'received', 'processing', 'reconciling'])

  function currentKey() {
    return view.id ? String(view.id) : 'new'
  }
  function isWaiting() {
    return Boolean(view.activeRequest && waitingStatuses.has(view.activeRequest.status))
  }
  function saveDraft() {
    drafts.set(currentKey(), input.value)
  }
  function restoreDraft() {
    input.value = drafts.get(currentKey()) || ''
    composeError.textContent = ''
    composeError.hidden = true
    syncComposer()
  }
  function setTitle() {
    titleEl.textContent = view.title || '新会话'
    titleEl.title = titleEl.textContent
  }
  function setSaveState(text, tone = 'idle') {
    saveEl.className = `deSaveState ${tone}`
    const symbol = tone === 'error' ? 'circle-alert' : tone === 'working' ? 'loader-circle' :
      tone === 'saved' ? 'circle-check' : 'clock-3'
    saveEl.innerHTML = `${icon(symbol, 14)}<span>${esc(text)}</span>`
  }
  function syncSaveState() {
    if (view.opening) return setSaveState('正在打开会话…', 'working')
    const active = view.activeRequest
    if (active && waitingStatuses.has(active.status)) {
      if (active.status === 'sending') return setSaveState('正在发送', 'working')
      if (active.status === 'unknown') return setSaveState('发送状态待确认', 'working')
      if (active.status === 'received') return setSaveState('消息已保存，等待处理', 'working')
      return setSaveState('正在处理，消息已保存', 'working')
    }
    if (active?.status === 'unconfirmed') return setSaveState('结果未确认', 'error')
    if (view.lastOutcome === 'failed') return setSaveState('处理失败，消息已保存', 'error')
    if (view.lastOutcome === 'cancelled') return setSaveState('请求已取消', 'idle')
    if (view.lastOutcome === 'error') return setSaveState('发送未成功，消息未保存', 'error')
    if (view.id || messages.querySelector('[data-message-id]')) return setSaveState('已自动保存', 'saved')
    return setSaveState('尚未发送', 'idle')
  }
  function syncComposer() {
    const busy = isWaiting() || view.opening
    const text = input.value.trim()
    const length = codePoints(text)
    composeCount.textContent = `${length}/${MAX_CHAT_LENGTH}`
    composeCount.classList.toggle('limit', length >= MAX_CHAT_LENGTH)
    const problem = length > MAX_CHAT_LENGTH ? `消息最多 ${MAX_CHAT_LENGTH} 个字。` : ''
    composeError.textContent = problem
    composeError.hidden = !problem
    input.disabled = busy
    voice.disabled = busy
    send.disabled = busy || !text || Boolean(problem)
    for (const button of quick.querySelectorAll('button')) button.disabled = busy
    for (const control of messages.querySelectorAll('[data-transient="pending"] button, [data-transient="pending"] select'))
      control.disabled = busy
  }
  function updateLoadBars() {
    loadBefore.hidden = !view.hasMoreBefore
    loadBefore.disabled = view.opening
    const after = Boolean(view.hasMoreAfter)
    foot.hidden = !after
    loadAfter.disabled = view.opening
    goLatest.disabled = view.opening
  }
  function refreshChrome() {
    setTitle()
    syncSaveState()
    syncComposer()
    updateLoadBars()
  }
  function showNotice(text, retry = null) {
    notice.innerHTML = `<span class="deChatNoticeText">${icon('circle-alert', 16)}<span>${esc(text)}</span></span>${retry ? '<button type="button" data-notice-retry>重试</button>' : ''}`
    notice.hidden = false
    noticeRetry = retry
  }
  function clearNotice() {
    notice.hidden = true
    notice.innerHTML = ''
    noticeRetry = null
  }
  function showSearchProblem(text) {
    historySearchError.textContent = text
    historySearchError.hidden = !text
  }
  function nearBottom() {
    return messages.scrollHeight - messages.scrollTop - messages.clientHeight < 64
  }
  function scrollToBottom() {
    messages.scrollTop = messages.scrollHeight
    newMessage.hidden = true
  }
  function messageHtml(message) {
    const id = esc(message.id)
    const sequence = esc(message.sequence)
    const request = esc(message.request_id || '')
    if (message.restricted) {
      return `<div class="deChatBubble assistant restricted" data-message-id="${id}" data-sequence="${sequence}">${icon('lock-keyhole', 16)}<span>${message.role === 'user' ? '该条消息因权限变化不可查看。' : '部分历史内容因权限变化不可查看。'}</span></div>`
    }
    if (message.role === 'user') {
      return `<div class="deChatBubble user" data-message-id="${id}" data-sequence="${sequence}" data-request-user="${request}">${esc(message.content || '')}</div>`
    }
    const payload = message.payload || {}
    if (message.payload_unsupported) {
      const link = message.run_id ? `<div class="deChatResultActions"><button type="button" data-run="${esc(message.run_id)}">查看完整结果</button></div>` : ''
      return `<div class="deChatBubble assistant" data-message-id="${id}" data-sequence="${sequence}" data-request-id="${request}"><p class="deChatBody">${esc(message.content || '')}</p><small class="deChatHint">此条结果的卡片版本暂不支持，已显示保存的正文。</small>${link}</div>`
    }
    if (payload.error) {
      const retry = payload.retryable && payload.request_id ? `<button type="button" data-chat-retry="${esc(payload.request_id)}" data-retry-kind="${esc(payload.kind || 'message')}">重新处理</button>` : ''
      return `<div class="deChatBubble assistant error" data-message-id="${id}" data-sequence="${sequence}" data-request-id="${request}"><p class="deChatBody">${esc(payload.message || message.content || '')}</p>${retry ? `<div class="deChatResultActions">${retry}</div>` : ''}</div>`
    }
    const reply = chatReply(payload, { content: message.content, historical: true })
    return `<div class="deChatBubble assistant${payload.started ? ' success' : ''}" data-message-id="${id}" data-sequence="${sequence}" data-request-id="${request}">${reply.html}</div>`
  }
  function insertMessages(list, { prepend = false } = {}) {
    if (!list?.length) return
    const html = list.map(messageHtml).join('')
    if (prepend) messages.insertAdjacentHTML('afterbegin', html)
    else {
      const transient = messages.querySelector('[data-transient]')
      if (transient) transient.insertAdjacentHTML('beforebegin', html)
      else messages.insertAdjacentHTML('beforeend', html)
    }
  }
  function reconcileMessages(list) {
    for (const message of list || []) {
      if (!message || messages.querySelector(`[data-message-id="${escapeSelector(message.id)}"]`)) continue
      if (message.role === 'user') {
        const optimistic = messages.querySelector(`[data-request-user="${escapeSelector(message.request_id)}"]:not([data-message-id])`)
        if (optimistic) {
          optimistic.dataset.messageId = message.id
          optimistic.dataset.sequence = message.sequence
          continue
        }
      }
      insertMessages([message])
    }
  }
  function pendingHtml(pending) {
    const controls = new Set(pending.controls || [])
    let html = chatRoleHead(pending.code, pending.role_name)
    html += `<p class="deChatBody">${esc(pending.message || '')}</p>`
    if (pending.state === 'project' && pending.projects?.length) {
      const labels = projectLabels(pending.projects)
      html += `<div class="deChatChoices" role="group" aria-label="选择项目">${pending.projects.map(project =>
        `<button type="button" data-chat-project="${esc(project.project_id)}">${icon('building-2', 16)}${esc(labels.get(project.project_id) || project.project_name || '项目名称未登记')}</button>`).join('')}</div>`
      if (pending.project_total > pending.projects.length) {
        html += `<small class="deChatHint">共 ${esc(pending.project_total)} 个可选项目，也可以直接说出完整项目名称。</small>`
      }
    }
    if (pending.state === 'category' && pending.options?.length) {
      const groups = new Map()
      for (const option of pending.options) {
        const group = option.group || '其他类别'
        if (!groups.has(group)) groups.set(group, [])
        groups.get(group).push(option)
      }
      html += `<div class="deChatCategory"><label><span class="visuallyHidden">选择隐患类别</span><select data-chat-category>
        <option value="">请选择隐患类别</option>${[...groups].map(([group, options]) => `<optgroup label="${esc(group)}">${options.map(option =>
          `<option value="${esc(option.value)}">${esc(option.label)}</option>`).join('')}</optgroup>`).join('')}</select></label>
        <button type="button" data-chat-category-send>继续</button></div>`
    }
    if (pending.mode === 'confirm') {
      const action = `data-action-id="${esc(pending.action_id || '')}" data-action-version="${esc(pending.action_version || '')}"`
      let actions = ''
      if (controls.has('confirm')) actions += `<button type="button" class="primary" data-chat-confirm ${action}>执行巡检</button>`
      if (controls.has('recheck')) actions += `<button type="button" data-chat-recheck ${action}>重新核对</button>`
      if (controls.has('cancel')) actions += `<button type="button" data-chat-cancel ${action}>取消</button>`
      if (actions) html += `<div class="deChatActions">${actions}</div>`
    }
    return html
  }
  function requestPendingText(status) {
    if (status === 'sending') return '正在发送…'
    if (status === 'unknown') return '发送状态待确认，正在核对…'
    if (status === 'received') return '消息已保存，等待处理…'
    return '正在处理，消息已保存…'
  }
  function renderTransients() {
    for (const node of [...messages.querySelectorAll('[data-transient]')]) node.remove()
    const active = view.activeRequest
    if (active && waitingStatuses.has(active.status)) {
      messages.insertAdjacentHTML('beforeend',
        `<div class="deChatBubble assistant pending" data-transient="request"><p class="deChatBody"><span class="deSpinner" aria-hidden="true"></span>${esc(requestPendingText(active.status))}</p></div>`)
    } else if (active?.status === 'unconfirmed') {
      const hideForAction = view.pending?.mode === 'confirm' &&
        ['unconfirmed', 'expired'].includes(view.pending?.state) && view.pending?.action_id === active.action_id
      if (!hideForAction) {
        const retry = active.retryable
          ? `<button type="button" class="primary" data-chat-retry="${esc(active.request_id)}" data-retry-kind="${esc(active.kind || 'message')}">重新处理</button>` : ''
        messages.insertAdjacentHTML('beforeend',
          `<div class="deChatBubble assistant error" data-transient="unconfirmed"><p class="deChatBody">结果未确认，请刷新状态或重新处理。</p><div class="deChatResultActions"><button type="button" data-refresh-request="${esc(active.request_id)}">刷新状态</button>${retry}</div></div>`)
      }
    }
    if (view.pending && !view.hasMoreAfter && !isWaiting() && !view.opening) {
      messages.insertAdjacentHTML('beforeend',
        `<div class="deChatBubble assistant dePendingBubble" data-transient="pending">${pendingHtml(view.pending)}</div>`)
    }
  }
  function activeFromStatus(status, kind, retryable, actionId, requestId) {
    if (status === 'unconfirmed') return { request_id: requestId, status, kind, retryable: Boolean(retryable), action_id: actionId }
    if (waitingStatuses.has(status)) return { request_id: requestId, status, kind }
    return null
  }
  function requestFromData(data) {
    return activeFromStatus(data.status, data.kind, data.retryable, data.action_id, data.request_id)
  }
  function applyConversationMeta(conversation) {
    if (!conversation) return
    view.title = conversation.title || '新会话'
    view.revision = conversation.revision ?? view.revision
    view.contextVersion = conversation.context_version ?? view.contextVersion
    view.pending = conversation.pending ?? null
  }
  function updateHistoryState(conversation, active = undefined) {
    const item = historyItem(conversation?.id)
    if (!item) return
    const title = conversation.title || item.title
    const revision = conversation.revision ?? item.revision
    if (active === undefined) active = item.active_request || null
    if (item.title === title && item.revision === revision &&
        JSON.stringify(item.active_request || null) === JSON.stringify(active || null)) return
    item.title = title
    item.revision = revision
    item.active_request = active
    renderHistory()
  }
  function storeSelection() {
    if (view.id) {
      storageSet(sessionStorage, selectedKey, String(view.id))
      storageSet(localStorage, recentKey, String(view.id))
    } else storageRemove(sessionStorage, selectedKey)
  }
  function renderHistory() {
    if (history.searchProblem) {
      historyList.innerHTML = `<div class="deHistoryEmpty">${icon('circle-alert', 24)}<p>${esc(history.searchProblem)}</p></div>`
      return
    }
    if (history.loading && !history.items.length) {
      historyList.innerHTML = '<p class="loading">正在加载历史会话…</p>'
      return
    }
    if (history.error) {
      historyList.innerHTML = `<div class="deHistoryEmpty">${icon('circle-alert', 28)}<p>${esc(history.error)}</p><button type="button" data-history-retry>重试</button></div>`
      return
    }
    if (!history.items.length) {
      historyList.innerHTML = history.query
        ? `<div class="deHistoryEmpty">${icon('search', 26)}<p>没有找到相关会话。</p><small>可尝试标题或消息中的关键词。</small></div>`
        : `<div class="deHistoryEmpty">${icon('inbox', 26)}<p>还没有历史会话。</p><small>发送第一条消息后会自动保存。</small></div>`
      return
    }
    const openItem = historyList.querySelector('details[open]')?.closest('[data-history-item]')?.dataset.historyItem || null
    const scrollTop = historyList.scrollTop
    let html = ''
    let group = ''
    const now = new Date()
    const todayDate = new Date(now.getFullYear(), now.getMonth(), now.getDate())
    const yesterdayDate = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
    const today = todayDate.getTime()
    const yesterday = yesterdayDate.getTime()
    for (const item of history.items) {
      const at = item.last_message_at ? new Date(item.last_message_at) : new Date(item.create_date)
      const day = new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime()
      const label = day === today ? '今天' : day === yesterday ? '昨天' : '更早'
      const hours = String(at.getHours()).padStart(2, '0') + ':' + String(at.getMinutes()).padStart(2, '0')
      const timeText = day === today || day === yesterday ? hours
        : at.getFullYear() === now.getFullYear() ? `${at.getMonth() + 1}/${at.getDate()}`
          : `${at.getFullYear()}/${at.getMonth() + 1}/${at.getDate()}`
      if (label !== group) {
        html += `<h3 class="deHistoryGroup">${label}</h3>`
        group = label
      }
      const active = view.id === item.id
      const q = history.query
      const title = highlightText(item.title, q)
      const snippet = q && item.preview && item.source && item.source !== 'title'
        ? `<span class="deHistorySnippet">${highlightText(item.preview, q)}</span>` : ''
      const badge = item.active_request
        ? `<span class="deHistoryBadge ${item.active_request.status === 'unconfirmed' ? 'amber' : ''}">${item.active_request.status === 'unconfirmed' ? '待核对' : '处理中'}</span>` : ''
      html += `<article class="deHistoryItem${active ? ' active' : ''}" data-history-item="${esc(item.id)}" data-history-revision="${esc(item.revision)}">
        <button type="button" class="deHistoryOpen" data-history-open="${esc(item.id)}" data-history-title="${esc(item.title)}" data-history-revision="${esc(item.revision)}" data-match-message="${esc(item.message_id || '')}" aria-current="${active ? 'true' : 'false'}">
          <span class="deHistoryTitle" title="${esc(item.title)}">${title}</span>
          <span class="deHistoryMeta">${esc(timeText)}${badge}</span>${snippet}
        </button>
        <details class="deHistoryMore"><summary class="tool" aria-label="更多操作：${esc(item.title)}" title="更多操作">${icon('ellipsis', 17)}</summary>
          <div class="deHistoryMenu">
            <button type="button" data-history-rename="${esc(item.id)}">${icon('pencil', 15)}重命名</button>
            <button type="button" class="danger" data-history-delete="${esc(item.id)}">${icon('trash-2', 15)}删除</button>
          </div>
        </details>
      </article>`
    }
    if (history.next) {
      html += `<button type="button" class="deHistoryMoreButton" data-history-more ${history.loadingMore ? 'disabled aria-busy="true"' : ''}>${history.loadingMore ? '正在加载…' : '加载更多'}</button>`
    }
    if (history.moreError) html += `<div class="deHistoryLoadError"><span>${esc(history.moreError)}</span><button type="button" data-history-more>重试</button></div>`
    historyList.innerHTML = html
    historyList.scrollTop = scrollTop
    if (openItem) {
      const details = historyList.querySelector(`[data-history-item="${escapeSelector(openItem)}"] details`)
      if (details) details.open = true
    }
  }
  async function loadHistory({ reset = false, silent = false } = {}) {
    if (history.searchProblem) return
    if (history.loading && !reset) return
    const query = history.query.trim()
    if (codePoints(query) > MAX_SEARCH_LENGTH) {
      history.searchProblem = `搜索内容最多 ${MAX_SEARCH_LENGTH} 个字。`
      showSearchProblem(history.searchProblem)
      renderHistory()
      return
    }
    history.searchProblem = ''
    showSearchProblem('')
    const seq = ++history.seq
    if (reset) {
      history.loading = true
      history.error = null
      history.moreError = null
      if (!silent) renderHistory()
    } else {
      history.loadingMore = true
      renderHistory()
    }
    try {
      const params = new URLSearchParams({ limit: '20' })
      if (query) params.set('q', query)
      if (!reset && history.next) params.set('cursor', history.next)
      const data = await api(base + '/conversations?' + params)
      if (seq !== history.seq || disposed) return
      history.items = reset ? data.items : history.items.concat(data.items)
      history.next = data.next_cursor
      history.loaded = true
      history.loading = false
      history.loadingMore = false
      history.error = null
      renderHistory()
    } catch (error) {
      if (seq !== history.seq || disposed) return
      history.loading = false
      history.loadingMore = false
      if (!reset && error.status === 409) return loadHistory({ reset: true, silent: true })
      if (reset) {
        history.items = []
        history.next = null
        history.error = error?.message || '历史会话加载失败。'
      } else history.moreError = error?.message || '加载更多失败。'
      renderHistory()
    }
  }
  function historyItem(id) {
    return history.items.find(item => item.id === String(id))
  }
  function updateHistoryItem(id, changes) {
    const item = historyItem(id)
    if (!item) return
    Object.assign(item, changes)
    renderHistory()
  }
  function closeDetails() {
    for (const details of historyList.querySelectorAll('details[open]')) details.open = false
  }
  function writePendingStorage() {
    const list = [...pendingMap.values()].map(p => ({ request_id: p.requestId, conversation_id: p.conversationId || null }))
    storageSet(sessionStorage, pendingKey, JSON.stringify(list))
  }
  function readPendingStorage() {
    try {
      const value = JSON.parse(storageGet(sessionStorage, pendingKey) || '[]')
      return Array.isArray(value) ? value.filter(item => item && typeof item.request_id === 'string' &&
        /^[A-Za-z0-9_.:-]{8,64}$/.test(item.request_id)) : []
    } catch { return [] }
  }
  function ensurePending(requestId, conversationId = null, viewToken = null, options = {}) {
    let pending = pendingMap.get(requestId)
    if (!pending) {
      pending = { requestId, conversationId: null, viewToken: null, attempts: 0, notFound: 0, busy: false,
        timer: null, sending: false, manual: false, status: null, kind: null, retryable: false,
        originalText: undefined, draftKey: null }
      pendingMap.set(requestId, pending)
    }
    if (conversationId) pending.conversationId = String(conversationId)
    if (viewToken != null) pending.viewToken = viewToken
    if (options.status) pending.status = options.status
    if (options.kind) pending.kind = options.kind
    if (options.retryable != null) pending.retryable = Boolean(options.retryable)
    if (options.manual != null) pending.manual = Boolean(options.manual)
    if (options.sending != null) pending.sending = Boolean(options.sending)
    if (options.originalText !== undefined) pending.originalText = options.originalText
    if (options.draftKey !== undefined) pending.draftKey = options.draftKey
    writePendingStorage()
    return pending
  }
  function removePending(pending) {
    if (pending.timer) clearTimeout(pending.timer)
    pending.timer = null
    pendingMap.delete(pending.requestId)
    writePendingStorage()
  }
  function clearPendingTimers() {
    for (const pending of pendingMap.values()) {
      if (pending.timer) clearTimeout(pending.timer)
      pending.timer = null
    }
  }
  function forgetConversationPending(conversationId, keep = null) {
    for (const pending of [...pendingMap.values()]) {
      if (String(pending.conversationId) === String(conversationId) && pending.requestId !== keep) removePending(pending)
    }
  }
  function schedulePending(pending, delay) {
    if (pending.timer) clearTimeout(pending.timer)
    pending.timer = null
    if (disposed || pending.manual || pending.sending || document.hidden) return
    pending.timer = setTimeout(() => { pending.timer = null; pollPending(pending) }, delay)
  }
  function backoff(pending) {
    const delays = [2000, 3000, 5000, 8000, 10000]
    return delays[Math.min(pending.attempts, delays.length - 1)]
  }
  function isDeletedConversationError(error) {
    return /会话已删除|会话不存在/.test(error?.message || '')
  }
  function resetForDeletedConversation(pending) {
    removePending(pending)
    forgetConversationPending(pending.conversationId)
    if (view.id === String(pending.conversationId)) {
      drafts.delete(String(pending.conversationId))
      storageRemove(sessionStorage, selectedKey)
      if (storageGet(localStorage, recentKey) === String(pending.conversationId)) storageRemove(localStorage, recentKey)
      resetToNew({ focus: true })
      showNotice('会话已删除，请新建会话。')
    } else {
      loadHistory({ reset: true, silent: true })
    }
  }
  function handleNotFound(pending) {
    pending.notFound += 1
    if (pending.notFound < 3) {
      schedulePending(pending, 2000)
      return
    }
    const original = pending.originalText
    const key = pending.draftKey
    if (original !== undefined && key) drafts.set(key, original)
    removePending(pending)
    if (speakRequestId === pending.requestId) speakRequestId = null
    const current = view.id === String(pending.conversationId) || (!view.id && pending.viewToken === view.token)
    if (current) {
      if (view.activeRequest?.request_id === pending.requestId) view.activeRequest = null
      for (const node of messages.querySelectorAll('[data-request-user]'))
        if (node.dataset.requestUser === pending.requestId) node.remove()
      view.lastOutcome = 'error'
      if (pending.kind === 'message' && original !== undefined) {
        input.value = original
        drafts.set(currentKey(), original)
        showNotice('发送未成功，服务器没有收到这条消息，已恢复输入，请重新发送。')
        input.focus()
      } else if (pending.kind === 'message') {
        showNotice('上次发送没有确认送达，原输入未保存，请重新输入。')
      } else {
        showNotice('操作未发送成功，请重新选择或重试。')
      }
      renderTransients()
      refreshChrome()
    } else if (original === undefined) {
      message(pending.kind === 'message' ? '上次发送没有确认送达，原输入未保存，请重新输入。'
        : '上一条操作没有确认送达，请重新选择或重试。', root, false)
    }
    loadHistory({ reset: true, silent: true })
  }
  async function pollPending(pending, { manual = false } = {}) {
    if (disposed || !root.isConnected || pending.busy || pending.sending) return
    if (document.hidden && !manual) return
    if (!storageGet(sessionStorage, 'auth')) return
    pending.busy = true
    try {
      const data = await api(base + '/conversation-requests/' + path(pending.requestId))
      if (disposed || !root.isConnected) return
      pending.notFound = 0
      pending.status = data.status
      pending.kind = data.kind
      pending.retryable = Boolean(data.retryable)
      pending.conversationId = data.conversation_id
      if (data.status === 'unconfirmed') pending.manual = true
      else if (waitingStatuses.has(data.status)) pending.manual = false
      writePendingStorage()
      if (data.status === 'unconfirmed') {
        pending.manual = true
        applyUnconfirmed(pending, data)
      } else if (terminalStatuses.has(data.status)) {
        applyTerminal(pending, data)
        removePending(pending)
      } else {
        applyProcessing(pending, data)
        pending.attempts += 1
        schedulePending(pending, backoff(pending))
      }
    } catch (error) {
      if (disposed || !root.isConnected) return
      if (error?.status === 404) {
        if (isDeletedConversationError(error)) resetForDeletedConversation(pending)
        else handleNotFound(pending)
      } else {
        pending.attempts += 1
        schedulePending(pending, backoff(pending))
        refreshChrome()
      }
    } finally {
      pending.busy = false
    }
  }
  function adoptRequestConversation(pending, data, responseView = view) {
    if (responseView.id === null && pending.viewToken === responseView.token && data.conversation_id) {
      responseView.id = String(data.conversation_id)
      responseView.lastOutcome = 'saved'
      for (const draftKeyName of ['new']) {
        const value = drafts.get(draftKeyName)
        if (value) drafts.set(responseView.id, value)
      }
      storeSelection()
    }
  }
  function applyProcessing(pending, data) {
    const current = view.id === String(data.conversation_id) || (!view.id && pending.viewToken === view.token)
    if (!current) return
    adoptRequestConversation(pending, data, view)
    applyConversationMeta(data.conversation)
    pending.viewToken = view.token
    view.activeRequest = { request_id: data.request_id, status: data.status, kind: data.kind }
    updateHistoryState(data.conversation, { request_id: data.request_id, status: data.status, kind: data.kind })
    reconcileMessages(data.messages)
    renderTransients()
    refreshChrome()
  }
  function applyUnconfirmed(pending, data) {
    const current = view.id === String(data.conversation_id) || (!view.id && pending.viewToken === view.token)
    if (!current) return
    adoptRequestConversation(pending, data, view)
    applyConversationMeta(data.conversation)
    pending.viewToken = view.token
    reconcileMessages(data.messages)
    view.activeRequest = { request_id: data.request_id, status: 'unconfirmed', kind: data.kind,
      retryable: Boolean(data.retryable), action_id: data.action_id }
    view.lastOutcome = 'saved'
    updateHistoryState(data.conversation, { request_id: data.request_id, status: 'unconfirmed', kind: data.kind })
    renderTransients()
    refreshChrome()
    loadHistory({ reset: true, silent: true })
  }
  function applyTerminal(pending, data) {
    const current = view.id === String(data.conversation_id) || (!view.id && pending.viewToken === view.token)
    if (!current) {
      if (data.conversation_id) loadHistory({ reset: true, silent: true })
      return
    }
    const wasNear = nearBottom()
    adoptRequestConversation(pending, data, view)
    applyConversationMeta(data.conversation)
    reconcileMessages(data.messages)
    view.activeRequest = null
    view.lastOutcome = data.status === 'completed' ? 'saved' : data.status === 'failed' ? 'failed' : 'cancelled'
    updateHistoryState(data.conversation, null)
    renderTransients()
    refreshChrome()
    if (data.status === 'completed' && data.messages?.some(message =>
      message.payload?.run || message.payload?.started)) onChanged()
    if (wasNear || !messages.querySelector('[data-message-id]')) scrollToBottom()
    else newMessage.hidden = false
    if (readToggle.getAttribute('aria-pressed') === 'true' && speakRequestId === pending.requestId &&
        data.status === 'completed') {
      const assistant = [...(data.messages || [])].reverse().find(message => message.role === 'assistant')
      const payload = assistant?.payload || {}
      const spoken = payload.message || payload.run?.result?.summary || assistant?.content || ''
      if (spoken && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel()
        window.speechSynthesis.speak(new SpeechSynthesisUtterance(spoken))
      }
    }
    if (speakRequestId === pending.requestId) speakRequestId = null
    if (data.status === 'completed' || data.status === 'failed') loadHistory({ reset: true, silent: true })
  }
  function applyConversation(detail, data, options = {}) {
    viewSeq += 1
    view.token = viewSeq
    view.id = detail.id
    view.title = detail.title || '新会话'
    view.revision = detail.revision ?? 1
    view.contextVersion = detail.context_version ?? 1
    view.pending = detail.pending || null
    view.activeRequest = detail.active_request || null
    view.hasMoreBefore = Boolean(data.has_more_before)
    view.hasMoreAfter = Boolean(data.has_more_after)
    view.first = data.items[0]?.sequence ?? null
    view.last = data.items.at(-1)?.sequence ?? null
    view.latest = data.latest_sequence || 0
    view.opening = false
    view.lastOutcome = view.activeRequest ? 'saved' : (data.items.length ? 'saved' : 'new')
    newMessage.hidden = true
    speakRequestId = null
    messages.innerHTML = data.items.map(messageHtml).join('')
    const around = options.hit || options.around || null
    if (view.activeRequest) {
      const pending = ensurePending(view.activeRequest.request_id, view.id, view.token, {
        status: view.activeRequest.status, kind: view.activeRequest.kind,
        retryable: view.activeRequest.retryable, manual: view.activeRequest.status === 'unconfirmed',
      })
      if (['received', 'processing', 'reconciling'].includes(view.activeRequest.status))
        schedulePending(pending, 0)
    }
    for (const pending of pendingMap.values())
      if (String(pending.conversationId) === view.id) pending.viewToken = view.token
    renderTransients()
    storageSet(sessionStorage, selectedKey, view.id)
    storageSet(localStorage, recentKey, view.id)
    restoreDraft()
    refreshChrome()
    renderHistory()
    clearNotice()
    if (around) {
      const node = messages.querySelector(`[data-message-id="${escapeSelector(around)}"]`)
      if (node) {
        node.classList.add('deChatHit')
        node.setAttribute('tabindex', '-1')
        const box = messages.getBoundingClientRect()
        const target = node.getBoundingClientRect()
        messages.scrollTop += target.top - box.top - messages.clientHeight / 2 + target.height / 2
        if (!options.initial) node.focus({ preventScroll: true })
      } else if (!options.initial) scrollToBottom()
    } else if (!options.keepScroll) scrollToBottom()
    if (!options.initial && !mobile.matches) input.focus()
    if (mobile.matches) closeDrawer(false)
  }
  async function openConversation(id, options = {}) {
    if (disposed) return false
    if (view.id === String(id) && !options.force && !options.around) {
      if (mobile.matches) closeDrawer(true)
      else if (!options.initial) input.focus()
      return true
    }
    saveDraft()
    const ticket = ++openTicket
    view.opening = true
    refreshChrome()
    try {
      const url = base + '/conversations/' + path(id)
      const query = options.around ? '?around_message_id=' + path(options.around) : ''
      const [detail, data] = await Promise.all([api(url), api(url + '/messages' + query)])
      if (ticket !== openTicket || disposed || !root.isConnected) return false
      openTicket += 1
      applyConversation(detail, data, { ...options, initial: Boolean(options.initial) })
      view.opening = false
      refreshChrome()
      return true
    } catch (error) {
      if (ticket !== openTicket || disposed) return false
      view.opening = false
      refreshChrome()
      if (options.initial) {
        if (error?.status === 404) return false
        throw error
      }
      if (error?.status === 404) loadHistory({ reset: true, silent: true })
      showNotice(error?.message || '打开会话失败，请稍后重试。', () => openConversation(id, { ...options, force: true }))
      return false
    }
  }
  function resetToNew({ focus = true, clearSelection = true } = {}) {
    viewSeq += 1
    view.token = viewSeq
    view.id = null
    view.title = '新会话'
    view.revision = null
    view.contextVersion = null
    view.pending = null
    view.activeRequest = null
    view.hasMoreBefore = false
    view.hasMoreAfter = false
    view.first = null
    view.last = null
    view.latest = 0
    view.lastOutcome = 'new'
    view.opening = false
    messages.replaceChildren()
    if (clearSelection) storageRemove(sessionStorage, selectedKey)
    restoreDraft()
    clearNotice()
    newMessage.hidden = true
    for (const details of historyList.querySelectorAll('details[open]')) details.open = false
    renderHistory()
    refreshChrome()
    if (mobile.matches) closeDrawer(false)
    if (focus) input.focus()
  }
  function closeDrawer(restoreFocus = true) {
    if (!panel.classList.contains('history-open')) return
    panel.classList.remove('history-open')
    shade.hidden = true
    historyToggle.setAttribute('aria-expanded', 'false')
    if (restoreFocus) historyToggle.focus()
  }
  function openDrawer() {
    if (!mobile.matches) {
      panel.classList.remove('history-collapsed')
      storageSet(localStorage, collapsedKey, '0')
      historyToggle.setAttribute('aria-expanded', 'true')
      historySearch.focus()
      return
    }
    panel.classList.add('history-open')
    shade.hidden = false
    historyToggle.setAttribute('aria-expanded', 'true')
    loadHistory({ reset: true, silent: true })
    historySearch.focus()
  }
  function applyCollapsed() {
    if (!mobile.matches) {
      const collapsed = storageGet(localStorage, collapsedKey) === '1'
      panel.classList.toggle('history-collapsed', collapsed)
      historyToggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true')
      if (panel.classList.contains('history-open')) closeDrawer(false)
    } else {
      panel.classList.remove('history-collapsed')
      historyToggle.setAttribute('aria-expanded', panel.classList.contains('history-open') ? 'true' : 'false')
    }
  }
  function openRename(id) {
    const item = historyItem(id)
    if (!item) return
    const currentTitle = item.title
    const revision = item.revision
    const dialogElement = dialog('重命名会话',
      `${field('会话标题', 'title', currentTitle, 'required autocomplete="off"')}
       <small>人工标题保存后不会被自动标题覆盖；最多 50 个字。</small>`,
      async (values, formData, box) => {
        const title = String(values.title || '').trim()
        const problem = titleProblem(title)
        if (problem) throw Error(problem)
        try {
          const saved = await api(base + '/conversations/' + path(id), { title, revision }, 'PATCH')
          updateHistoryItem(id, { title: saved.title, revision: saved.revision, title_restricted: false })
          if (view.id === String(id)) {
            view.title = saved.title
            view.revision = saved.revision
            refreshChrome()
          }
        } catch (error) {
          if (error?.status === 409) {
            const latest = await api(base + '/conversations/' + path(id)).catch(() => null)
            if (latest) {
              updateHistoryItem(id, { title: latest.title, revision: latest.revision,
                title_restricted: latest.title_restricted })
              if (view.id === String(id)) {
                view.title = latest.title
                view.revision = latest.revision
                refreshChrome()
              }
              const control = $('[name=title]', box)
              control.value = latest.title
              control.focus()
            }
            throw Error('标题已被其他页面修改，已载入最新标题，请重新编辑。')
          }
          throw error
        }
      }, '保存标题', 'deDialog')
    const control = $('[name=title]', dialogElement)
    control?.focus()
    control?.select()
  }
  function openDelete(id) {
    const item = historyItem(id)
    if (!item) return
    const active = item.active_request || (view.id === String(id) ? view.activeRequest : null)
    const warning = active
      ? `<p class="amber">该会话有${active.status === 'unconfirmed' ? '结果未确认' : '正在处理'}的请求。删除不会停止已开始的业务处理。</p>` : ''
    dialog('删除会话',
      `<p class="wide">删除此会话后，将无法从历史列表查看。关联巡检任务、工作台账和人工处理记录仍保留。已开始处理的请求可能继续完成。</p>${warning}`,
      async () => {
        try {
          await api(base + '/conversations/' + path(id), { revision: item.revision }, 'DELETE')
        } catch (error) {
          if (error?.status === 409) loadHistory({ reset: true, silent: true })
          throw error
        }
        forgetConversationPending(id)
        drafts.delete(String(id))
        history.items = history.items.filter(entry => entry.id !== String(id))
        if (view.id === String(id)) {
          storageRemove(sessionStorage, selectedKey)
          if (storageGet(localStorage, recentKey) === String(id)) storageRemove(localStorage, recentKey)
          resetToNew({ focus: true })
        } else renderHistory()
        showNotice('会话已删除。')
        loadHistory({ reset: true, silent: true })
      }, '删除会话', 'deDialog', 'danger')
  }
  async function returnToLatest() {
    if (!view.id) return
    await openConversation(view.id, { force: true, focus: false, keepScroll: false })
  }
  async function loadOlder(button) {
    if (!view.id || !view.hasMoreBefore || view.first == null) return
    const ticket = view.token
    await busy(button, async () => {
      try {
        const data = await api(base + '/conversations/' + path(view.id) + '/messages?before=' +
          encodeURIComponent(view.first) + '&limit=50')
        if (ticket !== view.token || !root.isConnected) return
        const height = messages.scrollHeight
        const top = messages.scrollTop
        const known = new Set([...messages.querySelectorAll('[data-message-id]')].map(node => node.dataset.messageId))
        insertMessages(data.items.filter(message => !known.has(String(message.id))), { prepend: true })
        messages.scrollTop = top + (messages.scrollHeight - height)
        view.hasMoreBefore = Boolean(data.has_more_before)
        if (data.items.length) view.first = data.items[0].sequence
        view.latest = data.latest_sequence || view.latest
        refreshChrome()
      } catch (error) {
        showNotice(error?.message || '加载更早消息失败。', () => loadOlder(loadBefore))
      }
    })
  }
  async function loadNewer(button) {
    if (!view.id || !view.hasMoreAfter || view.last == null) return
    const ticket = view.token
    await busy(button, async () => {
      try {
        const data = await api(base + '/conversations/' + path(view.id) + '/messages?after=' +
          encodeURIComponent(view.last) + '&limit=50')
        if (ticket !== view.token || !root.isConnected) return
        const wasNear = nearBottom()
        const known = new Set([...messages.querySelectorAll('[data-message-id]')].map(node => node.dataset.messageId))
        insertMessages(data.items.filter(message => !known.has(String(message.id))))
        view.hasMoreAfter = Boolean(data.has_more_after)
        if (data.items.length) view.last = data.items.at(-1).sequence
        view.latest = data.latest_sequence || view.latest
        renderTransients()
        refreshChrome()
        if (wasNear) scrollToBottom()
      } catch (error) {
        showNotice(error?.message || '加载更新消息失败。', () => loadNewer(loadAfter))
      }
    })
  }
  function replaceMessageElement(node, fresh) {
    if (node.contains(document.activeElement)) return false
    const holder = document.createElement('div')
    holder.innerHTML = messageHtml(fresh)
    const next = holder.firstElementChild
    if (!next) return false
    if (node.classList.contains('deChatHit')) next.classList.add('deChatHit')
    if (node.outerHTML === next.outerHTML) return false
    node.replaceWith(next)
    return true
  }
  async function refreshCurrentMeta() {
    if (!view.id || view.opening || disposed || refreshing) return
    refreshing = true
    const conversationId = view.id
    const ticket = view.token
    const localInFlight = view.activeRequest && ['sending', 'unknown'].includes(view.activeRequest.status)
    try {
      const [detail, latest] = await Promise.all([
        api(base + '/conversations/' + path(conversationId)),
        localInFlight || view.hasMoreAfter ? Promise.resolve(null)
          : api(base + '/conversations/' + path(conversationId) + '/messages?limit=50'),
      ])
      if (ticket !== view.token || disposed || !root.isConnected || conversationId !== view.id) return
      applyConversationMeta(detail)
      if (latest) {
        const near = nearBottom()
        const known = new Set()
        for (const node of [...messages.querySelectorAll('[data-message-id]')]) {
          const id = node.dataset.messageId
          known.add(id)
          const fresh = latest.items.find(message => String(message.id) === id)
          if (fresh) replaceMessageElement(node, fresh)
        }
        const additions = latest.items.filter(message => !known.has(String(message.id)) &&
          Number(message.sequence) > Number(view.last ?? 0))
        if (additions.length) {
          insertMessages(additions)
          view.last = Math.max(Number(view.last ?? 0), ...additions.map(message => Number(message.sequence)))
          view.latest = Math.max(Number(view.latest ?? 0), Number(latest.latest_sequence ?? 0))
          if (near) scrollToBottom()
          else newMessage.hidden = false
        }
      }
      const active = detail.active_request || null
      if (active?.request_id) {
        const pending = ensurePending(active.request_id, view.id, view.token, {
          status: active.status, kind: active.kind, retryable: active.retryable,
          manual: active.status === 'unconfirmed',
        })
        if (['received', 'processing', 'reconciling'].includes(active.status)) schedulePending(pending, 0)
        view.activeRequest = active
      } else if (view.activeRequest && !['sending', 'unknown'].includes(view.activeRequest.status)) {
        view.activeRequest = null
        if (view.lastOutcome === 'error' || view.lastOutcome === 'failed') view.lastOutcome = 'saved'
      }
      updateHistoryState(detail, active)
      renderTransients()
      refreshChrome()
    } catch {} finally {
      refreshing = false
    }
  }
  function previousForRetry(requestId, kind) {
    return async () => {
      const text = '重新处理'
      await sendMessage({ kind: kind || 'message', text, displayText: text, retryOf: requestId, focus: false })
    }
  }
  async function sendMessage({ kind = 'message', text = '', projectId = null, category = null,
    actionId = null, actionVersion = null, displayText = null, retryOf = null, focus = true } = {}) {
    const waiting = isWaiting()
    if (waiting || view.opening) return
    const trimmed = String(text ?? '').trim()
    if (kind === 'message' && !trimmed) return
    if (kind === 'message' && codePoints(trimmed) > MAX_CHAT_LENGTH) {
      composeError.textContent = `消息最多 ${MAX_CHAT_LENGTH} 个字。`
      composeError.hidden = false
      return
    }
    if (view.hasMoreAfter) {
      const before = view.token
      await returnToLatest()
      if (view.token !== before) return
      if (!view.id && kind !== 'message') return
      if (view.hasMoreAfter) return
    }
    saveDraft()
    const requestId = requestIdentifier()
    const conversationId = view.id
    const token = view.token
    const display = displayText ?? (kind === 'message' ? trimmed : kind === 'confirm' ? '执行' :
      kind === 'cancel' ? '取消' : kind === 'recheck' ? '重新核对' : kind === 'retry' ? '重新处理' : trimmed)
    const originalText = kind === 'message' ? input.value : undefined
    const draftKey = currentKey()
    clearNotice()
    messages.querySelectorAll('[data-transient]').forEach(node => node.remove())
    messages.insertAdjacentHTML('beforeend',
      `<div class="deChatBubble user" data-request-user="${esc(requestId)}">${esc(display)}</div>`)
    const pending = ensurePending(requestId, conversationId, token, {
      sending: true, status: 'sending', kind, originalText, draftKey,
    })
    if (conversationId) forgetConversationPending(conversationId, requestId)
    view.activeRequest = { request_id: requestId, status: 'sending', kind }
    view.requestId = requestId
    renderTransients()
    if (kind === 'message') {
      drafts.set(draftKey, '')
      input.value = ''
    }
    syncComposer()
    syncSaveState()
    if (readToggle.getAttribute('aria-pressed') === 'true') speakRequestId = requestId
    scrollToBottom()
    const body = { request_id: requestId }
    if (kind === 'message') body.message = trimmed
    if (projectId) body.project_id = projectId
    if (category) body.category = category
    if (actionId) body.action_id = actionId
    if (actionVersion != null) body.action_version = Number(actionVersion)
    if (kind === 'select_project' || kind === 'select_category' || kind === 'confirm' || kind === 'cancel' ||
        kind === 'recheck') {
      body.kind = kind
      body.context_version = view.contextVersion
    } else if (retryOf) {
      body.retry_of = retryOf
      body.kind = kind
      body.context_version = view.contextVersion
    } else body.kind = 'message'
    if (retryOf) body.retry_of = retryOf
    if (conversationId) body.context_version = view.contextVersion
    try {
      const accepted = conversationId
        ? await api(base + '/conversations/' + path(conversationId) + '/messages', body)
        : await api(base + '/conversations', { message: trimmed, request_id: requestId })
      if (disposed || !root.isConnected) return
      pending.sending = false
      pending.conversationId = accepted.conversation_id
      pending.kind = accepted.kind || kind
      pending.status = accepted.status
      pending.retryable = Boolean(accepted.retryable)
      pending.manual = accepted.status === 'unconfirmed'
      writePendingStorage()
      if (view.token === token && view.id === null) {
        view.id = accepted.conversation_id
        view.title = accepted.title || view.title
        view.revision = accepted.revision ?? view.revision
        view.contextVersion = accepted.context_version ?? view.contextVersion
        view.activeRequest = { request_id: requestId, status: accepted.status, kind: accepted.kind || kind }
        const optimisticUser = messages.querySelector(`[data-request-user="${escapeSelector(requestId)}"]`)
        if (optimisticUser && accepted.user_message_id) optimisticUser.dataset.messageId = accepted.user_message_id
        view.lastOutcome = 'saved'
        storageSet(sessionStorage, selectedKey, view.id)
        storageSet(localStorage, recentKey, view.id)
        renderTransients()
        refreshChrome()
        loadHistory({ reset: true, silent: true })
      } else if (view.token === token && String(view.id) === String(accepted.conversation_id)) {
        view.title = accepted.title || view.title
        view.revision = accepted.revision ?? view.revision
        view.contextVersion = accepted.context_version ?? view.contextVersion
        view.activeRequest = { request_id: requestId, status: accepted.status, kind: accepted.kind || kind }
        const optimisticUser = messages.querySelector(`[data-request-user="${escapeSelector(requestId)}"]`)
        if (optimisticUser && accepted.user_message_id) optimisticUser.dataset.messageId = accepted.user_message_id
        renderTransients()
        refreshChrome()
        loadHistory({ reset: true, silent: true })
      }
      pollPending(pending)
    } catch (error) {
      pending.sending = false
      if (error?.status && error.status >= 400 && error.status < 500) {
        removePending(pending)
        if (speakRequestId === requestId) speakRequestId = null
        const deleted = error.status === 404 && /会话已删除|会话不存在/.test(error.message || '')
        if (deleted && conversationId) {
          forgetConversationPending(conversationId)
          drafts.delete(String(conversationId))
          if (originalText !== undefined) drafts.set('new', originalText)
          if (view.token === token && view.id === String(conversationId)) {
            storageRemove(sessionStorage, selectedKey)
            if (storageGet(localStorage, recentKey) === String(conversationId)) storageRemove(localStorage, recentKey)
            resetToNew({ focus: true })
            showNotice('会话已删除，请新建会话。')
          } else {
            message('会话已删除，请新建会话。', root, false)
          }
          loadHistory({ reset: true, silent: true })
          return
        }
        if (view.token === token) {
          view.activeRequest = null
          for (const node of messages.querySelectorAll(`[data-request-user="${escapeSelector(requestId)}"]`)) node.remove()
          view.lastOutcome = 'error'
          if (originalText !== undefined) {
            input.value = originalText
            drafts.set(draftKey, originalText)
          }
          renderTransients()
          showNotice(error.message || '发送未成功，请检查后重试。')
          refreshChrome()
          if (focus) input.focus()
        } else if (originalText !== undefined) {
          drafts.set(draftKey, originalText)
        }
      } else {
        pending.status = 'unknown'
        pending.notFound = 0
        if (view.token === token) {
          view.activeRequest = { request_id: requestId, status: 'unknown', kind }
          renderTransients()
          refreshChrome()
        }
        schedulePending(pending, 2000)
      }
    }
  }
  function setReadAloud() {
    const on = readToggle.getAttribute('aria-pressed') !== 'true'
    readToggle.setAttribute('aria-pressed', String(on))
    readToggle.innerHTML = `${icon(on ? 'volume-2' : 'volume-x', 16)}${on ? '朗读已开' : '朗读已关'}`
  }
  function retryMessage(requestId, kind) {
    if (!view.contextVersion && view.id) return refreshCurrentMeta().then(() => previousForRetry(requestId, kind)())
    return previousForRetry(requestId, kind)()
  }
  async function refreshUnconfirmed(requestId) {
    const pending = pendingMap.get(requestId) || ensurePending(requestId, view.id, view.token)
    pending.manual = true
    await pollPending(pending, { manual: true })
  }
  function openRecheckHelper(btn) {
    const pending = view.pending
    return sendMessage({ kind: 'recheck', actionId: btn.dataset.actionId || pending?.action_id,
      actionVersion: btn.dataset.actionVersion || pending?.action_version, focus: false })
  }
  function probePending() {
    const entries = readPendingStorage()
    const probes = entries.map(async entry => {
      const pending = ensurePending(entry.request_id, entry.conversation_id, null, { sending: false })
      try {
        const data = await api(base + '/conversation-requests/' + path(entry.request_id))
        pending.status = data.status
        pending.kind = data.kind
        pending.retryable = Boolean(data.retryable)
        pending.conversationId = data.conversation_id
        if (data.status === 'unconfirmed') pending.manual = true
        if (terminalStatuses.has(data.status)) {
          removePending(pending)
          return { conversationId: data.conversation_id, terminal: true }
        }
        writePendingStorage()
        return { conversationId: data.conversation_id, pending }
      } catch (error) {
        if (error?.status === 404 && isDeletedConversationError(error)) {
          const conversationId = pending.conversationId
          removePending(pending)
          return { conversationId, deleted: true }
        }
        if (error?.status === 404) {
          pending.notFound = 1
          writePendingStorage()
        }
        return { pending }
      }
    })
    return Promise.all(probes)
  }
  async function restoreSession() {
    const selected = storageGet(sessionStorage, selectedKey)
    const recent = storageGet(localStorage, recentKey)
    resetToNew({ focus: false, clearSelection: false })
    const historyPromise = loadHistory({ reset: true, silent: false })
    const resumed = (await probePending()).filter(Boolean)
    await historyPromise
    const candidates = []
    const add = id => { if (id) candidates.push(String(id)) }
    add(selected)
    for (const result of resumed) {
      if (result.conversationId) add(result.conversationId)
      if (result.pending?.conversationId) add(result.pending.conversationId)
    }
    add(recent)
    for (const item of history.items) add(item.id)
    const tried = new Set()
    for (const id of candidates) {
      if (tried.has(id)) continue
      tried.add(id)
      let opened = false
      try {
        opened = await openConversation(id, { initial: true })
      } catch (error) {
        showNotice(error?.message || '历史会话加载失败。', () => openConversation(id, { force: true }))
        break
      }
      if (opened) break
      if (storageGet(sessionStorage, selectedKey) === id) storageRemove(sessionStorage, selectedKey)
      if (storageGet(localStorage, recentKey) === id) storageRemove(localStorage, recentKey)
    }
    for (const pending of pendingMap.values()) {
      if (pending.manual || pending.sending) continue
      if (view.id && String(pending.conversationId) === view.id) pending.viewToken = view.token
      schedulePending(pending, 0)
    }
    refreshChrome()
  }
  function handleHistoryClick(event) {
    const closeButton = event.target.closest('[data-history-close]')
    if (closeButton) { closeDrawer(true); return true }
    const toggle = event.target.closest('[data-history-toggle]')
    if (toggle) {
      if (mobile.matches) {
        if (panel.classList.contains('history-open')) closeDrawer(true)
        else openDrawer()
      } else if (panel.classList.contains('history-collapsed')) openDrawer()
      else closeDrawer(false)
      return true
    }
    if (event.target.closest('[data-history-collapse]')) {
      panel.classList.add('history-collapsed')
      storageSet(localStorage, collapsedKey, '1')
      historyToggle.setAttribute('aria-expanded', 'false')
      historyToggle.focus()
      return true
    }
    if (event.target.closest('[data-chat-new]')) {
      saveDraft()
      resetToNew({ focus: true })
      return true
    }
    const more = event.target.closest('[data-history-more]')
    if (more) { closeDetails(); loadHistory({ reset: false, silent: true }); return true }
    const retry = event.target.closest('[data-history-retry]')
    if (retry) { loadHistory({ reset: true, silent: true }); return true }
    const open = event.target.closest('[data-history-open]')
    if (open) {
      closeDetails()
      const id = open.dataset.historyOpen
      const match = open.dataset.matchMessage
      if (view.id === id && !match) {
        if (mobile.matches) closeDrawer(true)
        else input.focus()
      } else openConversation(id, match ? { around: match, hit: match } : {})
      return true
    }
    const rename = event.target.closest('[data-history-rename]')
    if (rename) { closeDetails(); openRename(rename.dataset.historyRename); return true }
    const remove = event.target.closest('[data-history-delete]')
    if (remove) { closeDetails(); openDelete(remove.dataset.historyDelete); return true }
    if (!event.target.closest('.deHistoryMore')) closeDetails()
    return false
  }
  function handleMessageClick(event) {
    const prompt = event.target.closest('[data-chat-prompt]')
    if (prompt) { if (!isWaiting()) sendMessage({ kind: 'message', text: prompt.dataset.chatPrompt, focus: false }); return true }
    const intent = event.target.closest('[data-chat-intent]')
    if (intent) {
      if (!isWaiting()) {
        const query = intent.dataset.intentQuery || ''
        const role = intent.dataset.chatIntent || ''
        sendMessage({ kind: 'message', text: role + '：' + query,
          displayText: '选择岗位：' + role + (query ? ' · ' + query : ''), focus: false })
      }
      return true
    }
    if (isWaiting()) return false
    const confirm = event.target.closest('[data-chat-confirm]')
    if (confirm) {
      const pending = view.pending
      sendMessage({ kind: 'confirm', actionId: pending?.action_id, actionVersion: pending?.action_version, focus: false })
      return true
    }
    const cancel = event.target.closest('[data-chat-cancel]')
    if (cancel) {
      const pending = view.pending
      sendMessage({ kind: 'cancel', actionId: pending?.action_id, actionVersion: pending?.action_version, focus: false })
      return true
    }
    const recheck = event.target.closest('[data-chat-recheck]')
    if (recheck) { openRecheckHelper(recheck); return true }
    const project = event.target.closest('[data-chat-project]')
    if (project) {
      sendMessage({ kind: 'select_project', projectId: project.dataset.chatProject,
        displayText: '选择项目：' + project.textContent.trim(), focus: false })
      return true
    }
    const categorySend = event.target.closest('[data-chat-category-send]')
    if (categorySend) {
      const select = $('[data-chat-category]', categorySend.closest('.deChatCategory'))
      const value = select?.value
      if (!value) { select?.focus(); return true }
      sendMessage({ kind: 'select_category', category: value,
        displayText: '选择隐患类别：' + select.selectedOptions[0].textContent, focus: false })
      return true
    }
    const retry = event.target.closest('[data-chat-retry]')
    if (retry) { retryMessage(retry.dataset.chatRetry, retry.dataset.retryKind || 'message'); return true }
    const refresh = event.target.closest('[data-refresh-request]')
    if (refresh) { refreshUnconfirmed(refresh.dataset.refreshRequest); return true }
    return false
  }
  function handleDialogClose(event) {
    if (event.target?.tagName === 'DIALOG' && root.isConnected) refreshCurrentMeta()
  }
  function handleVisibility() {
    if (document.hidden) {
      clearPendingTimers()
    } else {
      for (const pending of pendingMap.values()) if (!pending.manual && !pending.sending) pollPending(pending)
      refreshCurrentMeta()
    }
  }
  function handleIdentity(event) {
    if (event?.detail?.userId && event.detail.userId !== state.user?.id) {
      dispose()
    }
  }
  function handlePagehide() { dispose() }

  root.addEventListener('click', event => {
    const feedback = event.target.closest('[data-feedback]')
    if (feedback) {
      const group = feedback.closest('[data-feedback-run]')
      const runId = group?.dataset.feedbackRun
      if (!runId) return
      busy(feedback, async () => {
        const saved = await api(base + '/feedback', {
          run_id: Number(runId), feedback_type: feedback.dataset.feedback,
        })
        for (const button of group.querySelectorAll('[data-feedback]')) {
          const selected = button.dataset.feedback === saved.feedback?.feedback_type
          button.classList.toggle('selected', selected)
          button.setAttribute('aria-pressed', String(selected))
        }
        const label = feedbackLabels[saved.feedback?.feedback_type] || '已记录'
        group.querySelector('span').textContent = `已记录：${label}`
      })
      return
    }
    const copy = event.target.closest('[data-chat-copy]')
    if (copy) {
      busy(copy, async () => {
        try { await navigator.clipboard.writeText(copy.dataset.chatCopy || '') }
        catch { throw Error('浏览器未允许复制，请选择正文手动复制。') }
        const label = copy.innerHTML
        copy.textContent = '已复制'
        setTimeout(() => { if (copy.isConnected) copy.innerHTML = label }, 1800)
      })
      return
    }
    const speak = event.target.closest('[data-chat-speak]')
    if (speak) {
      if (!('speechSynthesis' in window)) { message('当前浏览器不支持朗读，请直接查看文字结果。'); return }
      window.speechSynthesis.cancel()
      window.speechSynthesis.speak(new SpeechSynthesisUtterance(speak.dataset.chatSpeak || ''))
      return
    }
    if (event.target.closest('[data-notice-retry]')) { const retry = noticeRetry; clearNotice(); retry?.(); return }
    if (event.target.closest('[data-chat-retry]')) { const button = event.target.closest('[data-chat-retry]'); retryMessage(button.dataset.chatRetry, button.dataset.retryKind || 'message'); return }
    if (event.target.closest('[data-refresh-request]')) { refreshUnconfirmed(event.target.closest('[data-refresh-request]').dataset.refreshRequest); return }
    if (event.target.closest('[data-load-before]')) { loadOlder(event.target.closest('[data-load-before]')); return }
    if (event.target.closest('[data-load-after]')) { loadNewer(event.target.closest('[data-load-after]')); return }
    if (event.target.closest('[data-go-latest]')) { returnToLatest(); return }
    if (event.target.closest('[data-new-message]')) { scrollToBottom(); return }
    if (handleHistoryClick(event)) return
    handleMessageClick(event)
  })
  root.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      if (mobile.matches && panel.classList.contains('history-open')) { closeDrawer(true); event.preventDefault(); return }
      if (historyList.querySelector('details[open]')) { closeDetails(); event.preventDefault() }
    }
    if (event.key === 'Tab' && mobile.matches && panel.classList.contains('history-open')) {
      const focusable = [...historyPanel.querySelectorAll('button:not([disabled]), input, summary, [tabindex]:not([tabindex="-1"])')]
        .filter(element => !element.hidden && element.offsetParent !== null)
      if (!focusable.length) return
      const first = focusable[0], last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) { last.focus(); event.preventDefault() }
      else if (!event.shiftKey && document.activeElement === last) { first.focus(); event.preventDefault() }
    }
  })
  input.addEventListener('input', () => { drafts.set(currentKey(), input.value); syncComposer() })
  form.addEventListener('submit', event => {
    event.preventDefault()
    const value = input.value.trim()
    if (!value || isWaiting()) return
    sendMessage({ kind: 'message', text: value, focus: true })
  })
  readToggle.onclick = setReadAloud
  voice.onclick = () => {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
    if (!Recognition) { message('当前浏览器不支持语音输入，请直接输入文字。'); return }
    const recognition = new Recognition()
    recognition.lang = 'zh-CN'
    recognition.interimResults = false
    voice.disabled = true
    voice.classList.add('recording')
    recognition.onresult = event => { input.value = event.results[0][0].transcript; drafts.set(currentKey(), input.value); syncComposer() }
    recognition.onerror = () => message('没有听清，请再试一次或直接输入文字。')
    recognition.onend = () => { voice.disabled = isWaiting() || view.opening; voice.classList.remove('recording') }
    try { recognition.start() }
    catch {
      voice.disabled = false
      voice.classList.remove('recording')
      message('语音输入没有启动，请再试一次或直接输入文字。')
    }
  }
  historySearch.addEventListener('input', () => {
    const value = historySearch.value
    const query = value.trim()
    if (codePoints(query) > MAX_SEARCH_LENGTH) {
      history.query = query
      history.searchProblem = `搜索内容最多 ${MAX_SEARCH_LENGTH} 个字。`
      showSearchProblem(history.searchProblem)
      renderHistory()
      return
    }
    history.query = query
    history.searchProblem = ''
    showSearchProblem('')
    clearTimeout(searchTimer)
    searchTimer = setTimeout(() => loadHistory({ reset: true, silent: false }), 300)
  })
  messages.addEventListener('scroll', () => { if (nearBottom()) newMessage.hidden = true })
  listen(document, 'visibilitychange', handleVisibility)
  listen(window, 'focus', () => {
    if (disposed) return
    for (const pending of pendingMap.values()) if (!pending.manual && !pending.sending) pollPending(pending)
    refreshCurrentMeta()
  })
  listen(window, 'identity', handleIdentity)
  listen(window, 'pagehide', handlePagehide)
  listen(document, 'close', handleDialogClose, true)
  listen(mobile, 'change', applyCollapsed)
  const dispose = () => {
    if (disposed) return
    disposed = true
    abort.abort()
    clearPendingTimers()
    if (searchTimer) clearTimeout(searchTimer)
    drafts.clear()
  }
  applyCollapsed()
  restoreDraft()
  refreshChrome()
  renderHistory()
  restoreSession()
  return dispose
}

function directory(rows) {
  return `<div class="panel deRoster">
    <div class="deColumns deLegend" aria-hidden="true"><span>工号与岗位</span><span>状态</span>
      <span>今日处理</span><span>待确认</span><span>采纳率</span><span>越权拦截</span><span>操作</span></div>
    ${rows.map(r => `<article class="deColumns dePerson" data-code="${r.code}">
      <div class="deWho">${mark(r)}<div><h3>${esc(r.role_name)}</h3><small>${r.code}　${level(r)}</small></div></div>
      <span class="deDuty ${r.status}">${states[r.status]}</span>
      <div class="deNumber"><span>今日处理</span>${r.today}</div>
      <div class="deNumber"><span>待确认</span>${r.pending ? `<button class="link" data-pending aria-label="查看${r.role_name}的 ${r.pending} 条待确认">${r.pending}</button>` : '0'}</div>
      <div class="deNumber"><span>采纳率</span>${percent(r.adoption)}</div>
      <div class="deNumber ${r.blocked_count ? 'red' : ''}"><span>越权拦截</span>${r.blocked_count}</div>
      <div class="deActions"><button class="deStart" data-start ${r.status === 'active' ? '' : 'disabled'}
        aria-label="为${r.role_name}安排任务">安排任务</button>
        <button class="tool" data-profile title="岗位详情与排班" aria-label="${r.role_name}详情与排班">${icon('ellipsis')}</button></div>
    </article>`).join('')}
  </div><p class="deFoot">采纳率按近 14 天提交确认的建议统计，暂无样本时显示“—”。点开岗位详情可查看返工率、节省工时和排班。</p>`
}

function roleDialog(row, catalog, refresh) {
  const names = row.tools.map(key => catalog.tools.find(t => t.name === key)?.label).join('、')
  const saved = row.timed ? (row.saved_seconds / 60).toFixed(1) + ' 分钟（' + row.timed + ' 条）' : '暂无耗时样本'
  dialog(row.role_name, `<p>${esc(row.purpose)}</p>${info({
    工号: row.code, 权限: level(row), 工具: names, 今日处理: row.today + ' 次', 待确认: row.pending + ' 条',
    采纳率: percent(row.adoption), 返工率: percent(row.rework), 节省工时: saved,
    越权拦截: row.blocked_count + ' 次', 最近拦截: row.last_blocked_at ? date(row.last_blocked_at) : null,
  })}<small>近 14 天提交 ${row.samples} 条，采纳 ${row.accepted} 条，其中修改 ${row.modified} 条。
  修改后采纳同时计入采纳和返工。节省工时扣除运行与人工确认时间。</small>
  ${select('值班状态', 'status', Object.entries(states).map(([value,label])=>opt(value,label,value===row.status)).join(''))}
  <small>休息或停用后，本账号不能给该岗位安排新任务。既有建议仍可查阅和处理。</small>`,
  async v => {
    if (row.status !== v.status) await api(base+'/roster/'+row.code, {status:v.status}, 'PATCH')
    await refresh('值班状态已保存。')
  }, '保存状态', 'deDialog')
}

function rules(catalog) {
  dialog('岗位权限', `<h3>只读与起草</h3><p>L0 提供可查阅的结果。L1 有建议时进入待我确认，未发现待办时只写台账。</p>
    <p>${hint}</p><h3>工具限制</h3><p>每次最多 ${catalog.max_steps} 步。禁止${esc(Object.values(catalog.forbidden).join('、'))}。同一账号当天重复提交相同参数会打开已有记录。</p>
    <h3>可用工具</h3>${catalog.tools.map(t=>`<p>${t.level}　${esc(t.label)}</p>`).join('')}
    <h3>考核口径</h3><p>采纳率目标不低于 80%，返工率不高于 10%，越权拦截目标为 0 次。无样本时不判定。工具越权会停用该岗位。</p>`,
  null, '', 'deDialog')
}

function controls(code, projects, catalog) {
  const labels = projectLabels(projects)
  const required = code === 'DE-05'
  const scope = select(required ? '项目' : '项目范围', 'project_id',
    opt('',required ? '请选择项目' : code === 'DE-07' ? '不限定项目（通用条款）' : '全部授权项目') +
    [...labels].map(([id,label])=>opt(id,label)).join(''), required ? 'required' : '')
  switch (code) {
    case 'DE-01':
      return `<div class="fields">${field('最多安排项目数', 'top', 5, 'min="1" max="20" required', 'number')}
        ${field('设备总上限（台）', 'capacity', 20, 'min="1" max="500" required', 'number')}</div>`
    case 'DE-05':
      return scope + select('隐患类别', 'category', opt('', '请选择隐患类别') +
        catalog.categories.map(c=>opt(c.code, c.category+' · '+c.name)).join('')) +
        field('作业区域（选填）', 'location', '', 'maxlength="100" placeholder="如东侧配电区"') +
        '<div data-staff role="status"></div>'
    case 'DE-06':
      return scope + field('统计天数（含今天）', 'days', 1, 'required min="1" max="31"', 'number') +
        field('专题关键词（选填）', 'subject', '', 'maxlength="60" placeholder="如临时用电"')
    case 'DE-07':
      return scope + `<div class="fields">${select('讲解对象','audience',['工人','管理人员','监理人员'].map(v=>opt(v,v)).join(''))}
        ${select('作业场景','site',['房建施工','市政施工','其他施工'].map(v=>opt(v,v)).join(''))}</div>
        <label>问题<textarea name="question" required maxlength="400" placeholder="如施工现场安全帽如何佩戴？"></textarea></label>`
    default: return scope
  }
}

function itemView(item) {
  let link = ''
  if (item.list_id) link = `<a href="#flow/${item.list_id}">查看整改流程${icon('chevron-right',15)}</a>`
  else if (item.task_id) {
    const focus = item.image_index == null ? '' : '/' + item.image_index + '/' + item.hazard_index
    link = `<a href="#task/${path(item.task_id)}/${item.device_id}${focus}">回看巡检证据${icon('chevron-right',15)}</a>`
  } else if (item.project_id) link = `<a href="#project/${path(item.project_id)}">项目档案${icon('chevron-right',15)}</a>`
  if (/^https?:\/\//i.test(item.source_url || '')) {
    link = `<a target="_blank" rel="noopener noreferrer" href="${esc(item.source_url)}">查阅出处${icon('arrow-up-right',15)}</a>`
  }
  return `<section class="deFinding"><h3>${esc([item.project_name,item.title].filter(Boolean).join(' · '))}</h3>
    <p class="deText">${esc(item.text)}</p>${item.locator?`<small>${esc(item.locator)}</small>`:''}${link}</section>`
}

function trace(r, catalog) {
  const input = r.input
  const model = r.result.model
  const called = r.steps.some(step => step.tool === 'deepseek_analysis')
  const category = catalog.categories.find(c=>c.code===input.category)
  const params = info({项目:r.result.project_name, 项目上限:input.top, 设备上限:input.capacity,
    统计天数:input.days, 专题:input.subject, 隐患类别:category?.name || input.category, 作业区域:input.location,
    补充当班资料:input.staff_count? input.staff_count+' 人':null, 讲解对象:input.audience, 场景:input.site, 问题:input.question,
    发起账号:'#'+r.owner_id, 运行耗时:r.duration_ms+' 毫秒',
    模型:called ? model?.model : '未调用',
    模型状态:({completed:'已生成',disabled:'已关闭',skipped:'已跳过',unavailable:'服务暂不可用',invalid:'结果未通过校验'})[model?.status] || '本地结果',
    令牌用量:called ? model?.usage?.total_tokens ?? '上游未返回用量' : null,
    重试来源:model?.retry_of ? '记录 #'+model.retry_of : null})
  return `<details class="deTrace"><summary>执行过程（${r.steps.length} 步）</summary>
    <div class="deSource"><span>${r.code} · 记录 #${r.run_id} · ${date(r.create_date)}</span></div>${params}
    ${r.steps.map((step,i)=>`<p>${i+1}. ${esc(step.label)} · ${step.count} ${esc(step.unit)} · ${step.duration_ms} 毫秒</p>`).join('')}</details>`
}

async function download(button, r, d) {
  const format = button.dataset.format
  const blob = await api(base+'/runs/'+r.run_id+'/report/'+format)
  if (!d.open) return
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = r.result.title+'草稿-'+r.result.day+'.'+format
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),30000)
}

function basisText(basis, code) {
  const labels={score:'风险分',reasons:code==='DE-05'?'匹配原因':'风险因素',available:'有效设备',selected:'建议抽检',node:'办理节点',round:'轮次',
    severity:'风险程度',overdue_hours:'逾期小时数（负数表示剩余时间）',urgency:'时限分级',result:'初判',confidence:'置信度',reused:'复用图片',
    photo:'整改后照片',description:'整改说明',permit:'许可编号',permit_file:'许可原件',candidate:'候选序号',
    trade:'协作工种',counts:'巡检统计',top:'高频隐患',trend:'逐日数据',title:'资料名称',article:'条文',
    original_text:'条文原文',verify:'适用条件',batches:'批次',devices:'台次',failed:'失败台次',found:'发现',high:'高风险',
    done:'已销项',pending:'未销项',closed:'期间销项',events:'去重事件',hits:'观测命中',overdue:'逾期',
    unclear:'无法判定帧',partial:'局部可判定帧',day:'日期',name:'类别',count:'数量'}
  const value=v=>Array.isArray(v)?v.map(value).join('；'):v&&typeof v==='object'?
    Object.entries(v).map(([k,x])=>(labels[k]||k)+' '+value(x)).join('，'):
    v===true?'有':v===false?'无':v==null?'未记录':String(v)
  return value(basis)
}

function evidence(r) {
  const {items,analysis=[],trend,basis}=r.result
  if (!items.length && !analysis.length && !trend) return ''
  const sources=new Map(analysis.map(p=>[p.source,p]))
  const title=r.code==='DE-07' ? (r.result.mode==='project_overview'?'项目概况依据':'规范依据与原文')
    : r.code==='DE-06'?'统计依据与巡检证据':'引用依据与明细'
  const references=[...sources.values()].map(p=>{
    const item=items[p.reference?.item_index]
    // 讲解员的条文、出处和链接一起展示，避免重复渲染同一段原文。
    const original=r.code==='DE-07' && item
    return `<div class="deCitation" data-source="${esc(p.source)}" tabindex="-1">
      <strong>依据 ${esc(p.source)}${!original && p.source_label?' · '+esc(p.source_label):''}</strong>
      ${original?itemView(item):`<p class="deText">${esc(basisText(p.basis,r.code))}</p>`}</div>`
  }).join('')
  const cited=new Set(analysis.map(p=>p.reference?.item_index))
  const remaining=items.filter((_,i)=>r.code!=='DE-07'||!cited.has(i))
  return `<details class="deBasis"><summary>${title}</summary>
    ${references}
    ${trend?trendChart(trend)+`<small>${esc(basis)}</small>`:''}
    ${remaining.map(itemView).join('')}
    <button type="button" class="link" data-copy-original>${icon('copy',16)}复制原文</button></details>`
}

function answer(r) {
  const {final:blocks,project_name}=r.result
  const modified=r.human_action==='modified' && r.human_text
  const historical=r.stale||r.human_action==='rejected'||r.result.model?.replaced_by
  const assisted=blocks.some(b=>b.sources.length)
  const title=modified?'修改后采纳的结果':historical?'历史结果':
    r.result.mode==='project_overview'?'项目概览':r.code==='DE-07'?(assisted?'讲解员回答':'规范讲解'):'最终结果'
  const context=project_name?`<strong class="deProject">${esc(project_name)}</strong>`:''
  const citation=source=>`<button type="button" class="link deRef" data-ref="${esc(source)}"
    aria-label="查看依据 ${esc(source)}">[${esc(source)}]</button>`
  const body=blocks.map(({heading,text,sources})=>`<div class="deBlock${sources.length?' deAnalysis':''}">
    ${heading?`<strong>${esc(heading)}</strong>`:''}
    <p class="deText">${esc(text)}${sources.map(citation).join('')}</p></div>`).join('')
  const note=assisted?'<small>DeepSeek 辅助整理，点击编号可核对依据。</small>':''
  const html=`<section class="deAnswer"><div class="split wrap"><h3>${title}</h3>
    <button type="button" class="link" data-copy>${icon('copy',16)}复制结果</button></div>${context}
    ${modified?`<p class="deText">${esc(modified)}</p><details><summary>数字员工原建议</summary>${body}${note}</details>`:body+note}
    </section>`
  const text=historical?'历史结果 · '+status(r)+'\n'+r.output:r.output
  return {html,text}
}

function modelNotice(r) {
  const model=r.result.model
  if (!model || !['unavailable','invalid','skipped'].includes(model.status)) return ''
  const retry=model.status!=='skipped' && !model.replaced_by && !r.human_action && !r.stale
  return `<div class="deModelNotice"><small>${esc(model.message)}</small>
    ${model.replaced_by?`<p>已重试，请查看工作台账中的记录 #${esc(model.replaced_by)}。</p>`:''}
    ${retry?'<button type="button" data-model-retry>重试 DeepSeek</button>':''}</div>`
}

function openRun(r, catalog, refresh, saved = null) {
  const data=r.result, todo=pending(r)
  const resultView=answer(r)
  const form=`<section class="deOpinion"><h3>记录人工判断</h3><small>${hint}</small>
    ${r.stale ? '<p class="amber">原工单的节点、轮次或期限已变化。请重新核对，或驳回此条历史建议。</p><button type="button" data-recheck>重新核对</button>' : ''}
    ${select('处理方式','decision',(r.stale ? '' : opt('accepted','采纳')+opt('modified','修改后采纳'))+opt('rejected','驳回'))}
    <label hidden data-edit><span></span><textarea name="opinion" maxlength="16000"></textarea></label>
    <details><summary>补充耗时（选填）</summary><div class="fields">
      ${field('原人工耗时（秒）','manual','','min="1" max="86400"','number')}
      ${field('本次确认耗时（秒）','review','','min="0" max="86400"','number')}</div>
      <small>请同时填写两项。系统会再扣除数字员工的运行时间。</small></details></section>`
  const d=dialog(r.role_name+' · '+status(r), `${resultView.html}${modelNotice(r)}
    ${r.duplicate?'<p class="deRepeat">今天已安排过相同任务，正在查看原记录。</p>':''}
    ${evidence(r)}${trace(r,catalog)}
    ${r.human_action?`<section class="deOpinion"><h3>人工处理 · ${status(r)}</h3><small>账号 #${r.human_by}　${date(r.handled_at)}</small>
      ${r.human_text && r.human_action!=='modified'?`<p class="deText">${esc(r.human_text)}</p>`:''}</section>`:''}${todo?form:''}`,
    todo ? async v=>{
      const text=v.decision==='accepted'?'':v.opinion.trim()
      if (v.decision==='modified'&&(!text||text===r.original.trim()||text===resultView.text.trim())) {
        throw Error('请填写修改后的建议，或直接选择采纳。')
      }
      if (Boolean(v.manual)!==Boolean(v.review)) throw Error('请同时填写两项耗时，或都留空。')
      try {
        const result=await api(base+'/action',{run_id:r.run_id,action:v.decision,text,
          ...(v.manual?{manual_seconds:+v.manual,review_seconds:+v.review}:{})})
        await refresh(result.message)
      } catch(error) {
        if ([403,404,409].includes(error.status)) {
          const latest=await api(base+'/runs/'+r.run_id).catch(()=>null)
          d.close()
          await refresh(error.message,true)
          if (latest) openRun(latest,catalog,refresh,v)
          return
        }
        throw error
      }
    } : null, r.stale ? '确认驳回' : '确认采纳', 'deDialog deOutput'+(data.trend?' agentDraft':''))
  for (const copy of d.querySelectorAll('[data-copy],[data-copy-original]')) {
    const label=copy.innerHTML
    copy.onclick=()=>busy(copy,async()=>{
      try {await navigator.clipboard.writeText(copy.hasAttribute('data-copy')?resultView.text:r.original)}
      catch {throw Error('浏览器未允许复制，请选择正文手动复制。')}
      copy.textContent='已复制'
      setTimeout(()=>{copy.innerHTML=label},1800)
    })
  }
  for (const ref of d.querySelectorAll('[data-ref]')) ref.onclick=()=>{
    const source=$(`[data-source="${ref.dataset.ref}"]`,d)
    $('.deBasis',d).open=true
    source.focus({preventScroll:true})
    source.scrollIntoView({block:'start'})
  }
  if (todo) {
    const choice=$('[name=decision]',d), edit=$('[data-edit]',d), area=$('textarea',edit), send=$('footer [type=submit]',d)
    const drafts={modified:'',rejected:''}
    let previous=choice.value
    choice.onchange=()=>{
      drafts[previous]=area.value
      previous=choice.value
      edit.hidden=previous==='accepted'
      const modify=previous==='modified'
      $('span',edit).textContent=modify?'修改后的建议':'驳回原因（选填）'
      area.required=modify
      area.value=drafts[previous]||''
      area.dispatchEvent(new Event('input',{bubbles:true}))
      send.textContent={accepted:'确认采纳',modified:'保存修改并采纳',rejected:'确认驳回'}[previous]
      send.className=previous==='rejected'?'danger':'primary'
      if (!edit.hidden && !r.stale) area.focus()
    }
    if (r.stale) {
      choice.onchange()
      $('[data-recheck]',d).onclick=e=>busy(e.currentTarget,async()=>{
        const input={...r.input}; delete input.staff_count
        const useModel=Boolean(r.result.model && r.result.model.status!=='disabled')
        const result=await api(base+'/run',{code:r.code,input,supersedes:r.run_id,use_model:useModel})
        if(d.open){ d.close(); openRun(result,catalog,refresh); await refresh() }
      })
    }
    if (saved) {
      choice.value=r.stale?'rejected':saved.decision
      choice.onchange()
      area.value=saved.opinion || ''
      area.dispatchEvent(new Event('input',{bubbles:true}))
      $('[name=manual]',d).value=saved.manual || ''
      $('[name=review]',d).value=saved.review || ''
    }
  } else if(data.revision) {
    $('form',d).insertAdjacentHTML('beforeend','<footer><button type="button" data-format="docx">下载 Word</button><button type="button" class="primary" data-format="pdf">下载 PDF</button></footer>')
    for(const button of d.querySelectorAll('[data-format]')) button.onclick=()=>busy(button,async()=>{
      try { await download(button,r,d) } catch(error) {
        if (error.status===409) {
          for(const link of d.querySelectorAll('[data-format]')) link.hidden=true
          $('footer',d).innerHTML='<a class="button primary" href="#reports">重新生成报告</a>'
        }
        if ([403,404].includes(error.status)) { d.close(); await refresh(error.message,true); return }
        throw error
      }
    })
  }
  const retry=$('[data-model-retry]',d)
  if(retry)retry.onclick=()=>busy(retry,async()=>{
    if(r.input.staff_count){
      const projects=await api('/projects')
      if(d.open){d.close();assign({...r,purpose:'请重新补充本次工种和当班区域。'},projects,catalog,result=>{
        openRun(result,catalog,refresh);refresh()
      },r)}
      return
    }
    const input={...r.input}; delete input.staff_count
    const result=await api(base+'/run',{code:r.code,input,supersedes:r.run_id,use_model:true})
    if(d.open){d.close();openRun(result,catalog,refresh);await refresh()}
  })
}

function records(list, mode) {
  if (!list.length) return empty(mode==='inbox'?'暂无待确认建议':'暂无工作记录',
    mode==='inbox'?'起草岗位提出建议后，会在这里等你处理。':'安排任务后，可在这里查看工作结果和人工意见。')
  return list.map(r=>`<article class="deRecord"><div>${mark(r)}</div><div>
    <small>${r.code}　${esc(r.role_name)} · #${r.run_id} · ${date(r.create_date)}</small>
    <h3>${esc([r.result.project_name,r.result.title].filter(Boolean).join(' · '))}</h3>
    <p>${esc(r.result.summary)}</p>
    </div><div class="row"><span class="${pending(r)?'amber':'muted'}">${status(r)}</span>
      <button data-run="${r.run_id}" class="deStart">${pending(r)?'查看并确认':'查看记录'}</button></div></article>`).join('')
}

function staffInputs(list) {
  if (!list.length) return '<small>当前没有可选负责人，运行后会记录检查结果。</small>'
  return `<details><summary>补充工种和当班区域（${list.length} 人）</summary>
    <small>按本次填写内容匹配，不定位，不保存班表。</small>
    ${list.map(p=>`<section data-person="${p.user_id}"><div class="split wrap"><strong>${esc(p.name)} · #${p.user_id}</strong>
      ${p.independent ? check('不在岗','away',false) : '<span class="amber">缺少独立审核人</span>'}</div>
      ${p.independent ? `<div class="fields">${field('工种','trade','','maxlength="48"')}${field('当班区域','area','','maxlength="100"')}</div>` : ''}</section>`).join('')}</details>`
}

function assign(row, projects, catalog, onRun, retryRun=null) {
  const d = dialog('安排任务 · '+row.role_name,
    `<p>${esc(row.purpose)}</p><small>${row.code}　${level(row)} · ${row.level==='L1'?'有建议时交你确认':'结果只写入工作台账'}</small>
     ${controls(row.code, projects, catalog)}
     ${retryRun ? '<input type="hidden" name="use_model" value="on">' :
       check('使用 DeepSeek 辅助分析','use_model',catalog.model?.default_enabled ?? false)}
     <small>${row.code==='DE-07'?'开启后会将问题和检索到的规范原文发送至 DeepSeek。请勿在问题中填写个人信息或项目机密。':'开启后会将分类和统计数据发送至 DeepSeek。'}调用可能产生费用，建议需人工核对。</small>
     <small>今天用相同参数安排任务时，会直接打开已有记录。</small>`,
    async (v, fd, el)=>{
      const input={}
      for (const key of ['project_id','subject','question','audience','site','category','location']) {
        if (v[key]) input[key]=v[key].trim()
      }
      for (const key of ['days','top','capacity']) if (v[key]) input[key]=Number(v[key])
      if (row.code==='DE-05') {
        input.staff=[...el.querySelectorAll('[data-person]:has([name=trade])')].map(person=>({
          user_id:Number(person.dataset.person),trade:$('[name=trade]',person).value.trim(),
          area:$('[name=area]',person).value.trim(),unavailable:$('[name=away]',person).checked,
        })).filter(p=>p.trade||p.area||p.unavailable)
      }
      const result=await api(base+'/run',{code:row.code,input,use_model:!!v.use_model,
        ...(retryRun?{supersedes:retryRun.run_id}:{})})
      if (el.open) {
        el.close()
        onRun(result)
      }
    }, '开始任务', 'deDialog')
  if (row.code !== 'DE-05') return
  const project=$('[name=project_id]',d), box=$('[data-staff]',d), start=$('footer [type=submit]',d)
  let request=0
  project.onchange=async()=>{
    const id=project.value, seq=++request
    box.replaceChildren()
    if (!id) {start.disabled=false;return}
    start.disabled=true
    box.innerHTML=loading
    try {
      const data=await api(base+'/tools?project_id='+path(id))
      if (d.open && seq===request) box.innerHTML=staffInputs(data.staff)
    } catch(e) {
      if (seq===request) {
        box.innerHTML=`<p class="red">${esc(e.message)}</p>`
        project.value=''
      }
    } finally {
      if (seq===request) start.disabled=false
    }
  }
  if(retryRun){
    project.value=retryRun.input.project_id
    $('[name=category]',d).value=retryRun.input.category
    $('[name=location]',d).value=retryRun.input.location||''
    for (const control of [project,$('[name=category]',d),$('[name=location]',d)]) {
      const fixed=document.createElement('input')
      fixed.type='hidden'
      fixed.name=control.name
      fixed.value=control.value
      control.after(fixed)
      control.disabled=true
    }
    project.onchange()
  }
}

export async function employees({page, header, active}) {
  if (!active()) return
  header('数字员工', `<button class="deRules">${icon('shield-check',17)}岗位权限</button>${tool('reload','刷新','refresh-cw')}`)
  const [initial, catalog] = await Promise.all([api(base+'/roster'), api(base+'/tools')])
  if (!active()) return
  let roster=initial, mode='roster', filter='', cursor=null, list=[], ticket=0
  $('#head .deRules').onclick=()=>rules(catalog)
  page.innerHTML=`<section class="dePage">
    <div class="dePageHead">
      <p>数字员工会在你有权限的项目中查找依据、整理简报或拟定巡检计划。发起巡检前需要你确认。</p>
    </div>
    ${employeeChat()}
    <div class="split wrap deToolbar"><div class="seg" role="group" aria-label="数字员工视图">
      ${Object.entries(tabs).map(([k,label])=>`<button type="button" data-mode="${k}" aria-pressed="${mode===k}">${label}${k==='inbox'?'<span data-count></span>':''}</button>`).join('')}</div>
      <label class="deFilter" hidden><span class="visuallyHidden">按岗位筛选</span>
        <select aria-label="按岗位筛选">${opt('','全部岗位')+roster.map(r=>opt(r.code,r.role_name)).join('')}</select></label>
      <span class="deOnDuty"></span></div>
      <div role="status" class="deMessage"></div><div class="deData"></div></section>`
  const root=$('.dePage',page), panel=$('.deData',root), note=$('.deMessage',root)
  const filterBox=$('.deFilter',root), selection=$('select',filterBox)
  const disposeChat = setupEmployeeChat(root, () => { if (root.isConnected) render({reload:true}) })
  function chrome() {
    const sum=roster.reduce((n,r)=>n+r.pending,0)
    $('[data-count]',root).textContent=sum?String(sum):''
    const onDuty=$('.deOnDuty',root)
    onDuty.textContent=roster.filter(r=>r.status==='active').length+' 人值班 · 共 '+roster.length+' 个岗位'
    onDuty.hidden=mode!=='roster'
    filterBox.hidden=mode==='roster'
    selection.value=filter
    for(const b of root.querySelectorAll('[data-mode]')) b.setAttribute('aria-pressed', String(mode===b.dataset.mode))
  }
  async function render({reload=false,more=false,notice='',problem=false}={}) {
    const id=++ticket
    if(!active())return
    note.textContent=notice
    note.className='deMessage '+(problem?'red':'green')
    chrome()
    const params=new URLSearchParams()
    if(filter) params.set('code',filter)
    if(more && cursor) params.set('before',cursor)
    if(!more) panel.innerHTML=loading
    try {
      if(reload){
        const updated=await api(base+'/roster')
        if(!active()||ticket!==id)return
        roster=updated
        chrome()
      }
      if(mode==='roster'){
        panel.innerHTML=directory(roster)
        return
      }
      const data=await api(base+'/'+mode+'?'+params)
      if(!active()||ticket!==id)return
      cursor=data.next_before
      list=more?list.concat(data.items):data.items
      panel.innerHTML=`<div class="panel deJournal">${records(list,mode)}</div>${cursor?'<button class="deMore">加载更多</button>':''}`
    } catch(e) {
      if(!active()||ticket!==id)return
      panel.innerHTML=`<div class="panel">${empty('未能加载'+tabs[mode],e.message,'<button data-retry>重试</button>','circle-alert')}</div>`
    }
  }
  function refresh(notice,problem=false) {
    return render({reload:true,notice,problem})
  }
  selection.onchange=()=>{filter=selection.value;render()}
  root.onclick=e=>{
    const b=e.target.closest('button')
    if(!b||b.disabled)return
    const row=roster.find(r=>r.code===b.closest('[data-code]')?.dataset.code)
    if(b.dataset.mode || b.hasAttribute('data-pending')){
      mode=b.dataset.mode||'inbox'
      filter=row?.code||''
      render({reload:true})
    } else if(b.hasAttribute('data-profile')) roleDialog(row,catalog,refresh)
    else if(b.hasAttribute('data-start')) busy(b,async()=>{
      const projects=row.code==='DE-01'?[]:await api('/projects')
      if(active()&&b.isConnected)assign(row,projects,catalog,r=>{
        if(!active())return
        openRun(r,catalog,refresh)
        refresh()
      })
    })
    else if(b.dataset.run)busy(b,async()=>{
      const record=await api(base+'/runs/'+b.dataset.run)
      if(active()&&b.isConnected)openRun(record,catalog,refresh)
    })
    else if(b.matches('.deMore'))busy(b,()=>render({more:true}))
    else if(b.hasAttribute('data-retry'))render({reload:true})
  }
  await render()
  return disposeChat
}
