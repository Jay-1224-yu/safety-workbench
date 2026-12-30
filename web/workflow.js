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
  globalCan,
  go,
  has,
  icon,
  info,
  message,
  opt,
  path,
  photo,
  projectName,
  reload,
  roles,
  select,
  state,
  table,
  tool,
  watchUpdates,
} from './base.js'
import { bindEvidence, evidencePhoto, hazard, hazardRules, observationInfo, openDraft, openEvidence, videoInterval } from './inspections.js'
import { smsSettings, trialDialog } from './sms.js'
import { modelField, modelName } from './models.js'
import { verificationLabel, verificationSummary, verificationView } from './rectification-verification.js'

const listsUrl = '/rectification-lists'
const flowsUrl = '/rectification-flows'
const detailsUrl = '/rectification-details/'
const maxBatchItems = 20
const panel = (content) => '<section class="panel">' + content + '</section>'
const link = (route, id, text) => `<a class="link" href="#${route}/${path(id)}">${esc(text)}</a>`
const detectionLink = source => source ? `<a class="link" href="#task/${path(source.task_id)}/${source.detail_id}/${source.image_index}/${source.hazard_index}">核对 AI 初筛</a>` : ''
const pid = (id, name) => can('projects', id)
  ? `<a class="link projectLink" href="#project/${path(id)}">${esc(projectName({ project_id: id, project_name: name }))}</a>` : esc(projectName({ project_id: id, project_name: name }))
const stages = { worker: '待整改', recheck: '待 AI 复核', rejected: '待重新提交', done: '整改完成' }
const reviewerName = (node, route) => route
  ? (node === 'supervisor' ? '监理单位负责人' : '建工单位负责人')
  : ({ supervisor: '总监理工程师', contractor: '施工单位', regulator: '住建局' }[node] || roles[node])
const stage = (node, route) => stages[node] || `待${reviewerName(node, route)}审核`
const sources = { bureau: '住建局', platform: '平台管理员', supervision: '监理单位', construction: '建工单位' }
const supervisionHandoff = (route) => route === 'bureau' || route === 'platform'

function stepPerson(person, route) {
  const codes = person.role_codes || [person.role_code]
  const titles = codes.map((code) => code === 'supervisor' && route ? '监理单位负责人' : roles[code]).filter(Boolean)
  const accountTitle = { 0: '平台管理员', 1: '单位主账号' }[person.account_level] || '项目职位未登记'
  return `<span class="rectStepPerson"><b>${esc(person.real_name)}</b><span>${esc(person.org_name || '单位未登记')}</span><span>${esc(titles.join('、') || accountTitle)}</span></span>`
}

function stepPeople(label, people, route) {
  if (!people.length) return ''
  return `<span class="rectStepPeople"><span>${label}</span>${people.map((person) => stepPerson(person, route)).join('')}</span>`
}

function sharedReview(item, route, record) {
  const person = record?.person || item?.reviewed_by
  if (person) {
    const label = (record?.approved ?? item?.approved) ? '已审核通过' : '已驳回'
    return stepPeople(label + ' · 审核人', [person], route)
  }
  if (!item?.eligible_reviewers) return ''
  if (!item.eligible_reviewers.length) return '<span>项目尚未配置可审核的负责人</span>'
  const label = item.eligible_reviewers.length === 1 ? '审核负责人' : '可审核负责人'
  return stepPeople(label, item.eligible_reviewers, route)
}

function flowEvidence(row, item, kind, label) {
  const url = row.display_items || (row.items && !item.detail_id && !item.duplicate_of && kind === 'before')
    ? `${flowsUrl}/${path(row.id)}/items/${path(item.item_id)}/evidence/${kind}${item.feedback_id ? '?feedback_id=' + path(item.feedback_id) : ''}`
    : item.detail_id ? `${detailsUrl}${path(item.detail_id)}/evidence/${kind}?round_no=${item.round_no || 0}`
    : row.current_node ? `${detailsUrl}${path(row.id)}/evidence/${kind}?round_no=${row.round_no}` : ''
  if (!url) return ''
  if (kind === 'before' && item.evidence_frames?.length > 1) {
    return `<div class="flowEvidenceGrid">${item.evidence_frames.map((frame, i) => evidencePhoto(
      url + (url.includes('?') ? '&' : '?') + 'frame=' + frame.image_index,
      '取证画面 ' + (i + 1), frame.bbox_pixels)).join('')}</div>`
  }
  return evidencePhoto(url, label, kind === 'before' ? item.bbox_pixels ?? null : undefined)
}

function flowRecords(row, item, upload) {
  const items = row.display_items || (!upload && row.items?.filter(entry => !entry.duplicate_of)) || [item || row]
  return `<div class="flowRecords">${items.map((entry) => {
    const feedback = row.feedback?.at(-1)
    const submitted = feedback || entry
    const hasFeedback = !!(feedback || entry.feedback_id)
    return `<article><h3>隐患 #${entry.item_id || entry.id} · ${esc(entry.title || row.title || '隐患记录')}</h3>
      ${upload ? hasFeedback ? `
        ${entry.upload_person ? stepPeople('上传人', [entry.upload_person], row.rectification_route) : ''}
        <p class="rectStepNote">${esc(submitted.description || '未填写整改说明')}</p>
        <p class="muted">第 ${submitted.round_no || row.round_no || 1} 轮 · ${date(submitted.created_at || entry.submitted_at)}</p>
        <div class="flowEvidenceGrid">${flowEvidence(row, entry, 'after', '整改后照片')}
        ${submitted.has_camera || submitted.camera_image ? flowEvidence(row, entry, 'camera', '同设备抓拍') : ''}</div>`
        : '<p class="muted">尚未上传整改说明和照片</p>'
      : `${info({ 设备: entry.equipment_id, 录像时段: videoInterval(entry), ...observationInfo(entry), 位置: entry.location, 风险等级: entry.severity,
          隐患描述: entry.evidence, ...hazardRules(entry), 整改措施: entry.rectification })}${flowEvidence(row, entry, 'before', '巡检原图')}
          ${row.display_items && row.can_review_detection ? detectionLink(entry.report_source) : ''}`}
    </article>`
  }).join('')}</div>`
}

function recheckRecords(items, route, row) {
  return `<div class="flowRecords">${items.map((entry) => {
    const title = entry?.item_id
      ? `<h3>隐患 #${esc(entry.item_id)} · ${esc(entry.title || '隐患记录')}</h3>` : ''
    if (!entry?.result && !entry?.feedback_id && !entry?.id)
      return `<article>${title}<p class="rectRecheck muted">尚未上传整改，暂无复核结果</p></article>`
    const evidenceUrl = row.current_node
      ? kind => `${detailsUrl}${path(row.id)}/evidence/${kind}?round_no=${entry.round_no || row.round_no}`
      : kind => `${flowsUrl}/${path(row.id)}/items/${path(entry.item_id)}/evidence/${kind}?feedback_id=${path(entry.feedback_id)}`
    return `<article>${title}<div class="rectRecheck">${entry.result ? verificationView(entry, evidenceUrl)
      : `<p class="muted">${route ? '正在校验整改证据' : '等待整改人发起复核'}</p>`}</div></article>`
  }).join('')}</div>`
}

function workflow(row, item = null) {
  const route = row.rectification_route
  const entry = item || row
  const reviewers = entry.stages || (route ? [route === 'construction' ? 'contractor' : 'supervisor'] : [])
  const submission = row.feedback?.at(-1) || (item?.feedback_id ? item : null)
  const rechecks = row.display_items || row.items?.filter((entry) => !entry.duplicate_of) || [submission]
  const hasResults = rechecks.some((entry) => entry?.result)
  const decisions = row.approvals?.filter((a) => a.feedback_id === submission?.id) || []
  const approval = decisions.filter((a) => a.approved).at(-1)
  const assignedAt = item?.assigned_at || row.assigned_at
  const handoff = supervisionHandoff(route) || !route
  const steps = [
    ['inspection', '巡检', 'scan-line', row.inspection_started_at || row.inspected_at, route && sources[route] + '发起巡检'],
    ...(route === 'construction' ? [] : [['listed', '生成隐患清单', 'list-checks', row.listed_at || row.created_at]]),
    ...(handoff ? [['handoff', route ? '监理单位负责人' : '派发整改', 'send', assignedAt,
      item?.handoff_name || row.handoff_name || (route ? '交接隐患清单' : '派发隐患清单')]] : []),
    ['worker', route ? '建工单位安全员' : '整改人员', 'user-round', assignedAt, item?.responsible_name || row.responsible_name],
    ['upload', '上传整改', 'cloud-upload', submission?.created_at || submission?.submitted_at],
    ['recheck', 'AI 复核', 'scan-eye'],
    ...reviewers.map((node) => {
      const record = decisions.find((a) => a.node_code === node)
      return [node, reviewerName(node, route) + '审核', 'clipboard-check', record?.created_at || item?.reviewed_at, record?.opinion]
    }),
    ['done', '整改完成', 'circle-check', row.completed_at || item?.completed_at, approval || item?.completed_at ? '负责人已审核通过' : '审核通过后完成整改'],
  ]
  const node = item?.current_node ?? row.current_node
  const current = node === 'rejected' || node === 'worker' ? 'upload'
    : !node && handoff ? 'handoff' : node || 'worker'
  const index = steps.findIndex(([key]) => key === current)
  const finished = current === 'done'
  const count = finished ? steps.length : Math.max(index, 0)
  const label = item || !row.current_node ? '整改流程' : '整改进度'
  const stepStates = steps.map(([key], i) => {
    if (finished || i < index && (key !== 'recheck' || submission?.result)) return 'complete'
    if (i === index) return 'current'
    if (key === 'recheck' && submission && !submission.result) return 'pending'
    return 'waiting'
  })
  const complete = stepStates.filter((status) => status === 'complete').length
  const detailText = ([key, title, , time, description], state) => {
    const status = key === 'recheck' && hasResults ? '查看结果'
      : state === 'complete' ? '已完成'
      : state === 'pending' ? '复核中'
      : state === 'current' ? (node === 'rejected' ? '已退回' : '当前步骤') : '待处理'
    return { key, title, time, description, status }
  }
  const percent = Math.round(complete / steps.length * 100)
  // 同一批次可能部分已复核、部分仍在复核，已有结论只在选择节点后展示。
  const initial = current === 'recheck' && hasResults ? -1 : Math.min(count, steps.length - 1)
  const captions = steps.map((step, i) => detailText(step, stepStates[i]))
  const reviewerNode = route === 'construction' ? 'contractor' : 'supervisor'
  const closer = approval?.person || (entry.approved && entry.reviewed_by)
  const participants = {
    inspection: row.inspection_person ? stepPeople('巡检发起人', [row.inspection_person], route) : '',
    handoff: entry.handoff_person ? stepPeople('交接人', [entry.handoff_person], route)
      : stepPeople('可交接负责人', row.eligible_handoff || [], route),
    worker: entry.worker_person ? stepPeople('整改负责人', [entry.worker_person], route)
      : stepPeople('可领取的安全员', row.eligible_workers || [], route),
    upload: entry.upload_person ? stepPeople('上传人', [entry.upload_person], route) : '',
    done: current === 'done' && closer ? stepPeople('销项审核人', [closer], route) : '',
  }
  function captionContent(s) {
    const record = decisions.find((a) => a.node_code === s.key)
    const reviewEntry = ((s.key === reviewerNode && route) || s.key === entry.reviewed_node) ? entry : null
    const people = participants[s.key] || (reviewers.includes(s.key) &&
      sharedReview(reviewEntry, route, record))
    const showNote = s.description && record
    if (s.key === 'recheck') return recheckRecords(rechecks, route, row)
    if (s.key === 'inspection' && route === 'construction')
      return participants.inspection + flowRecords(row, item, false)
    if (s.key === 'listed' || s.key === 'upload') return flowRecords(row, item, s.key === 'upload')
    return (people || `<span>${esc(s.description || s.status)}</span>`) +
      (people && showNote ? `<span class="rectStepNote">${esc(s.description)}</span>` : '')
  }
  return `<section class="panel padded rectTimeline" aria-label="${label}">
    <div class="split wrap">
      <div><h2>${label}</h2><p class="muted">${route ? sources[route] + '发起' : '历史整改流程'}</p></div>
      <div class="rectTimelineCount"><strong>${percent}%</strong><span>已完成 ${complete} / ${steps.length} 步</span></div>
    </div>
    <progress max="${steps.length}" value="${complete}" aria-label="已完成的整改步骤"></progress>
    <ol class="rectTimelineSteps">
      ${steps.map(([key, title, symbol], i) => `<li class="rectStep ${stepStates[i]}">
        <button type="button" data-flow-step="${i}" aria-controls="rect-step-detail" aria-pressed="${i === initial}" ${stepStates[i] === 'current' ? 'aria-current="step"' : ''}>
          <span class="rectStepIcon">${icon(stepStates[i] === 'complete' && key !== 'recheck' ? 'check' : symbol)}</span>
          <strong>${esc(title)}</strong><small>${esc(captions[i].status)}</small>
        </button></li>`).join('')}
    </ol>
    <div class="rectStepDetail" id="rect-step-detail" aria-live="polite" ${initial < 0 ? 'hidden' : ''}>
      ${captions.map((s, i) => `<div ${i !== initial ? 'hidden' : ''}><strong>${esc(s.title)}</strong>
        ${captionContent(s)}
        ${s.key === reviewerNode && item?.review_detail_id ? `<span class="rectReviewAction">${link('detail', item.review_detail_id, '去审核')}</span>` : ''}
        ${s.time ? `<time datetime="${esc(s.time)}">${date(s.time)}</time>` : ''}</div>`).join('')}
    </div>
  </section>`
}

function bindWorkflow(page) {
  const disposePhotos = bindEvidence(page)
  const timeline = $('.rectTimeline', page)
  if (!timeline) return disposePhotos
  const detail = $('#rect-step-detail', timeline)
  timeline.addEventListener('click', (e) => {
    const control = e.target.closest('[data-flow-step]')
    if (!control) return
    timeline.querySelector('[aria-pressed="true"]')?.setAttribute('aria-pressed', 'false')
    control.setAttribute('aria-pressed', 'true')
    const selected = detail.children[Number(control.dataset.flowStep)]
    for (const caption of detail.children) caption.hidden = caption !== selected
    detail.hidden = false
    selected.querySelector('.rectRecheck')?.scrollIntoView({ block: 'nearest' })
  })
  return disposePhotos
}

export async function flows({ page, active, header }) {
  header('整改流程', tool('reload', '刷新整改流程', 'refresh-cw'))
  const selected = new Map()
  let number = 1
  async function render() {
    const data = await api(flowsUrl + '?page=' + number)
    if (!active()) return
    for (const row of data.items) {
      if (selected.has(row.id) && !row.can_delete) selected.delete(row.id)
    }
    page.innerHTML = (data.has_deletable ? `<div class="split wrap sectionTitle rectBatchBar">
      <div class="row wrap"><button type="button" data-select-all-flows>全选可删除流程</button>
      <button type="button" data-clear-flows class="link">取消选择</button></div>
      <div class="row wrap"><small class="muted" role="status" data-flow-selection></small>
      <button type="button" class="danger" data-delete-flows>删除所选</button></div>
    </div>` : '') + panel(table(
      [...(data.has_deletable ? ['选择'] : []), '项目', '巡检批次', '发起方', '已完成隐患', '操作'],
      data.items.map((r) => [
        ...(data.has_deletable ? [r.can_delete
          ? `<label class="check"><input type="checkbox" data-pick-flow="${esc(r.id)}" aria-label="选择 ${esc(projectName(r))} · ${esc(r.task_id.slice(0, 8))}" ${selected.has(r.id) ? 'checked' : ''}></label>`
          : '—'] : []),
        esc(projectName(r)), esc(r.task_id.slice(0, 8)), esc(sources[r.rectification_route] || '历史巡检'),
        `${r.completed_count} / ${r.item_count}`, link('flow', r.id, '查看流程'),
      ]),
      '暂无可查看的整改流程',
    )) + (number > 1 || data.has_next ? `<div class="row flowPager">
      <button type="button" data-flow-page="-1" ${number === 1 ? 'disabled' : ''}>上一页</button>
      <span>第 ${number} 页</span>
      <button type="button" data-flow-page="1" ${data.has_next ? '' : 'disabled'}>下一页</button></div>` : '')
    page.querySelectorAll('[data-flow-page]').forEach((b) => {
      b.onclick = () => busy(b, async () => {
        const previous = number
        number += Number(b.dataset.flowPage)
        try {
          await render()
        } catch (error) {
          number = previous
          throw error
        }
      })
    })
    if (!data.has_deletable) return
    const boxes = [...page.querySelectorAll('[data-pick-flow]')]
    const deleteButton = $('[data-delete-flows]', page)
    const clearButton = $('[data-clear-flows]', page)
    const selectAll = $('[data-select-all-flows]', page)
    function syncSelection() {
      for (const box of boxes) box.checked = selected.has(Number(box.dataset.pickFlow))
      $('[data-flow-selection]', page).textContent = `已选 ${selected.size} 条`
      deleteButton.disabled = clearButton.disabled = !selected.size
    }
    boxes.forEach((box) => {
      box.onchange = () => {
        const id = Number(box.dataset.pickFlow)
        if (box.checked) selected.set(id, data.items.find((row) => row.id === id))
        else selected.delete(id)
        syncSelection()
      }
    })
    selectAll.onclick = () => busy(selectAll, async () => {
      const rows = await api(flowsUrl + '/deletable')
      if (!active()) return
      selected.clear()
      for (const row of rows) selected.set(row.id, row)
      syncSelection()
    })
    clearButton.onclick = () => { selected.clear(); syncSelection() }
    deleteButton.onclick = () => {
      const rows = [...selected.values()]
      const preview = dialog(
        '删除整改流程',
        `<p class="wide">将删除以下 ${rows.length} 条流程，并关闭相关整改待办。巡检原始记录和历史办理记录会保留。</p>
        <ul class="wide flowDeleteList">${rows.map((row) => `<li>${esc(projectName(row))} · ${esc(row.task_id.slice(0, 8))}</li>`).join('')}</ul>`,
        (_, __, reviewDialog) => {
          reviewDialog.close()
          const confirmation = dialog(
            '再次确认删除',
            `<p class="wide">确定删除这 ${rows.length} 条整改流程并关闭相关待办吗？</p>`,
            async () => {
              const result = await api(flowsUrl + '/delete', { ids: rows.map((row) => row.id) })
              if (!active()) return
              selected.clear()
              number = 1
              await render()
              if (active()) message(`已删除 ${result.deleted} 条整改流程。`, page, true)
            },
            `删除 ${rows.length} 条流程`,
            '',
            'flowDeleteConfirm',
          )
          $('[data-action=close]:not(.tool)', confirmation)?.focus()
        },
        '继续删除',
      )
      $('[data-action=close]:not(.tool)', preview)?.focus()
    }
    syncSelection()
  }
  await render()
}

const flowItemOrder = [null, 'worker', 'rejected', 'recheck', 'safety', 'manager', 'contractor', 'supervisor', 'regulator', 'done']
function earliestFlowItem(items) {
  return flowItemOrder.map((node) => items.find((item) => (item.current_node ?? null) === node)).find(Boolean)
}

export async function flow({ page, active, id, header }) {
  const row = await api(flowsUrl + '/' + path(id))
  if (!active()) return
  header('整改流程', tool('reload', '刷新整改流程', 'refresh-cw'))
  const pending = !row.rectification_route ? '待派单'
    : supervisionHandoff(row.rectification_route) ? '待监理单位负责人交接' : '待建工单位安全员领取'
  const completed = row.items.filter((item) => item.current_node === 'done').length
  const pendingReviews = row.items.filter((item) => item.review_detail_id)
  page.innerHTML = `<section class="panel padded split wrap flowContext">
    <div><h2>${esc(projectName(row))}</h2><small class="muted">巡检批次 ${esc(row.task_id.slice(0, 8))} · 已完成 ${completed} / ${row.items.length} 项隐患</small></div>
    ${row.items.length > 1 ? select('查看进度', 'flow_item', opt('', '批次进度（以最早未完成节点为准）') +
      row.items.map((item) => opt(item.item_id, `隐患 #${item.item_id} · ${item.current_node ? stage(item.current_node, row.rectification_route) : pending}`)).join(''), '') : ''}
    <div data-flow-review-shortcut hidden></div>
  </section><div data-shared-flow></div>`
  const chart = $('[data-shared-flow]', page)
  const picker = $('[name=flow_item]', page)
  const shortcut = $('[data-flow-review-shortcut]', page)
  let disposePhotos
  const render = () => {
    disposePhotos?.()
    const item = row.items.find((entry) => String(entry.item_id) === picker?.value) || earliestFlowItem(row.items)
    shortcut.hidden = !!picker?.value || !!item?.review_detail_id || !pendingReviews.length
    shortcut.innerHTML = shortcut.hidden ? '' : link('detail', pendingReviews[0].review_detail_id, `审核待办（${pendingReviews.length} 条）`)
    chart.innerHTML = item ? workflow({ ...row, display_items: picker?.value ? [item] : row.items }, item) : empty('暂无有效隐患')
    disposePhotos = item ? bindWorkflow(chart) : null
  }
  if (picker) picker.onchange = render
  render()
  return () => disposePhotos?.()
}
export async function lists({ page, active, header }) {
  header('整改清单', tool('reload', '刷新', 'refresh-cw'))
  const rows = await api(listsUrl)
  if (!active()) return
  page.innerHTML = panel(
    table(
      ['清单', '项目', '巡检批次', '有效隐患', '待交接或领取', '已完成', '操作'],
      rows.map((r) => [
        '#' + r.id,
        pid(r.project_id, r.project_name),
        r.task_id ? (can('tasks', r.project_id) ? link('task', r.task_id, r.task_id.slice(0, 8)) : esc(r.task_id.slice(0, 8))) : '—',
        r.item_count,
        r.item_count - r.assigned_count,
        r.completed_count,
        link('list', r.id, '查看清单'),
      ]),
      '暂无可查看的项目清单',
    ),
  )
}
let currentList, currentDetail
export async function list({ page, active, id, header }) {
  const r = await api(listsUrl + '/' + path(id))
  if (!active()) return
  currentList = r
  const dispatch = r.can_dispatch
  const claim = r.can_claim
  const selectable = dispatch || claim
  const eligible = (i) => !i.detail_id && !i.duplicate_of
  const n = r.items.filter(eligible).length
  const route = r.rectification_route
  const waitLabel = supervisionHandoff(route) ? '待监理单位负责人交接' : route ? '待建工单位安全员领取' : '待派单'
  header(
    '整改清单 #' + r.id,
    selectable && n ? btn('merge', '合并重复项') + (claim
      ? btn('claim', '领取整改', 'clipboard-check', 'primary')
      : btn('assign', route ? '交接给安全员' : '派单', 'send', 'primary')) : '',
  )
  const pending = r.items.find(eligible)
  const earliest = pending || earliestFlowItem(r.items.filter((i) => !i.duplicate_of))
  page.innerHTML = `${route ? workflow(r, earliest) : ''}
  <div class="split sectionTitle"><h2>${pid(r.project_id, r.project_name)} · ${n ? `${waitLabel} ${n} 项` : '隐患记录'}</h2>${selectable && n ? '<label class="check"><input type="checkbox" id="all">全选待处理项</label>' : ''}</div>
  ${selectable && n ? `<div class="row wrap draftActions">${btn('listDraft', claim ? '领取建议' : '派单建议', 'clipboard-list', '', 'dispatch')}${btn('listDraft', '催办草稿', 'bell', '', 'reminder')}<small>勾选待处理项，每次最多 20 项</small></div>` : ''}
  <section class="panel padded">${r.items
    .map(
      (i) => `<article class="entry">
   <div class="split wrap">${selectable && eligible(i) ? `<label class="check"><input name="item" type="checkbox" value="${i.item_id}">条目 #${i.item_id}</label>` : '条目 #' + i.item_id}
   ${i.duplicate_of ? '已合并至 #' + i.duplicate_of : i.detail_id ? ((dispatch || claim || can('progress', r.project_id)) ? link('detail', i.detail_id, stage(i.current_node, route)) : esc(stage(i.current_node, route))) : waitLabel}</div>
   <p class="muted">设备 ${esc(i.equipment_id)} · 隐患 #${i.hazard_id} · ${esc(i.hazard_code)}${i.frame_index == null ? '' : ' · 第 ' + i.frame_index + ' 帧'}</p>
   ${hazard(i, '', flowEvidence(r, i, 'before', '巡检原图'))}${i.merge_reason ? info({ 合并原因: i.merge_reason }) : ''}</article>`,
    )
    .join('')}</section>`
  if ($('#all'))
    $('#all').onchange = (e) =>
      page.querySelectorAll('[name=item]').forEach((c) => (c.checked = e.target.checked))
  return bindWorkflow(page)
}
function selected() {
  const ids = [...document.querySelectorAll('[name=item]:checked')].map((c) => +c.value)
  if (!ids.length) throw Error('请先勾选要处理的隐患。')
  return ids
}
actions.listDraft = (kind) => openDraft(kind, { list_id: currentList.id, item_ids: selected() },
  kind === 'dispatch' && currentList.can_claim ? '领取建议' : '')
actions.merge = () => {
  const ids = selected()
  if (ids.length !== 2) throw Error('请选择同设备、同编码的两条隐患。')
  const r = currentList
  const [a, b] = r.items.filter((i) => ids.includes(i.item_id))
  if (a.equipment_id !== b.equipment_id || a.hazard_code !== b.hazard_code)
    throw Error('所选隐患的设备或编码不一致。')
  dialog(
    '合并重复隐患',
    `<p class="wide muted">项目：${esc(projectName(r))}</p>` + select(
      '保留条目',
      'keep',
      [a, b].map((i) => opt(i.item_id, '#' + i.item_id + ' · ' + i.title)).join(''),
    ) +
      area('人工核实原因', 'reason', 500) +
      '<p>另一条将保留证据，不再单独派发。</p>',
    async (v) => {
      await api(listsUrl + '/' + r.id + '/merge', {
        keep_item_id: +v.keep,
        duplicate_item_id: ids.find((i) => i !== +v.keep),
        reason: v.reason,
      })
      reload()
    },
    '确认合并',
  )
}
actions.assign = async () => {
  const ids = selected()
  const r = currentList
  const handoff = supervisionHandoff(r.rectification_route)
  const members = await api(handoff ? listsUrl + '/' + r.id + '/assignees' : '/projects/' + path(r.project_id) + '/members')
  const workers = new Map()
  for (const member of members) {
    if (!handoff && !member.can_rectify) continue
    const { user_id, real_name, org_name, role_code } = member
    if (!workers.has(user_id)) workers.set(user_id, { real_name, org_name, roleNames: [] })
    workers.get(user_id).roleNames.push(handoff ? '建工单位安全员' : roles[role_code] || role_code)
  }
  if (!workers.size) throw Error('该项目暂无整改人员，请先在项目详情中授权。')
  const workerContext = (worker) => [worker.org_name, worker.roleNames.join('、')].filter(Boolean).join(' · ')
  const options = [...workers]
    .map(([id, worker]) => opt(id, `${worker.real_name} · ${workerContext(worker)} · #${id}`))
    .join('')
  const d = dialog(
    handoff ? '交接给建工单位安全员' : '派发整改工单',
    `<p>项目：${esc(projectName(r))} · 已选择 ${ids.length} 项隐患</p>` +
      `<div class="dispatchAssignee">
        ${select('整改负责人', 'responsible_id', options, 'required aria-describedby="responsible-context"')}
        <small id="responsible-context"></small>
      </div>` +
      field('整改期限（北京时间）', 'deadline', '', 'required', 'datetime-local') +
      area('整改要求', 'requirement'),
    async (v) => {
      await api(listsUrl + '/' + r.id + '/orders', {
        ...v,
        deadline: v.deadline + ':00+08:00',
        item_ids: ids,
        responsible_id: +v.responsible_id,
      })
      if (!handoff && can('progress', r.project_id)) go('progress', r.project_id)
      else reload()
    },
    handoff ? '确认交接' : '确认派单',
  )
  const assignee = $('[name=responsible_id]', d)
  const context = $('#responsible-context', d)
  function updateContext() {
    context.textContent = workerContext(workers.get(+assignee.value))
  }
  assignee.onchange = updateContext
  updateContext()
}
actions.claim = () => {
  const ids = selected()
  const r = currentList
  dialog('领取整改', `<p>项目：${esc(projectName(r))}</p><p>领取所选的 ${ids.length} 项隐患。领取后可上传整改说明和现场照片。</p>`, async () => {
    const order = await api(listsUrl + '/' + r.id + '/claim', { item_ids: ids })
    if (order.details.length === 1) go('detail', order.details[0].detail_id)
    else go('orders', order.order_id)
  }, '确认领取')
}
async function orderTable({ page, active, id, header, setUnreadCount }, view, title, none, action, taskId) {
  const projectFilter = view === 'progress'
  header(
    taskId ? title + ' · 批次 ' + taskId.slice(0, 8) : id && !projectFilter ? title + ' · ' + id : title,
    id ? btn('allOrders', projectFilter ? '全部项目' : '全部工单', '', '', projectFilter ? 'progress' : 'orders') : tool('reload', '刷新', 'refresh-cw'),
  )
  const url = '/rectifications?' + new URLSearchParams({ view, ...(taskId ? { task_id: taskId } : {}) })
  const scoped = rows => id ? rows.filter(r => (projectFilter ? r.project_id : String(r.order_id)) === id) : rows
  let rows = scoped(await api(url))
  if (!active()) return
  const render = () => {
    if (projectFilter && id) header(title + (rows.length ? ' · ' + projectName(rows[0]) : ''), btn('allOrders', '全部项目', '', '', 'progress'))
    drawOrders(page, rows, view, none, action, Boolean(id))
  }
  render()
  const delay = () => rows.some(r => r.current_node === 'recheck') ? 2500 : view === 'reviews' ? 5000 : 0
  const status = document.createElement('p')
  status.className = 'muted'
  status.setAttribute('role', 'status')
  const inform = text => {
    status.textContent = text
    if (text) page.prepend(status)
    else status.remove()
  }
  return watchUpdates(active, delay, async available => {
    const next = scoped(await api(url))
    if (!available()) return
    if (JSON.stringify(next) === JSON.stringify(rows)) {
      inform('')
      return
    }
    // 只保留仍属于本轮、同一节点且可办理的勾选项。
    const revision = r => JSON.stringify([r.detail_id, r.round_no, r.feedback_id, r.current_node])
    const selected = new Set([...page.querySelectorAll('[data-batch-id]:checked')].map(el => Number(el.dataset.batchId)))
    const previous = new Set(rows.filter(r => selected.has(r.detail_id)).map(revision))
    const keep = new Set(next.filter(r => previous.has(revision(r))).map(r => String(r.detail_id)))
    const expanded = new Map([...page.querySelectorAll('[data-order-toggle]')].map(el =>
      [el.dataset.orderKey, el.getAttribute('aria-expanded') === 'true']))
    const focused = document.activeElement
    const focusKey = focused?.closest('[data-order-toggle]')?.dataset.orderKey
    const scroll = $('.scroll', page)?.scrollLeft || 0
    rows = next
    render()
    for (const toggle of page.querySelectorAll('[data-order-toggle]')) {
      if (expanded.has(toggle.dataset.orderKey)) setOrderExpanded(page, toggle, expanded.get(toggle.dataset.orderKey))
      if (focusKey === toggle.dataset.orderKey) toggle.focus({ preventScroll: true })
    }
    for (const box of page.querySelectorAll('[data-batch-id]')) {
      box.checked = keep.has(box.dataset.batchId)
      if (focused?.dataset.batchId === box.dataset.batchId) box.focus({ preventScroll: true })
    }
    $('[data-batch-id]', page)?.dispatchEvent(new Event('change'))
    if (scroll && $('.scroll', page)) $('.scroll', page).scrollLeft = scroll
    if (selected.size > page.querySelectorAll('[data-batch-id]:checked').length)
      inform('部分明细状态已更新，请重新核对勾选项。')
    if (setUnreadCount && can('inbox')) {
      const unread = await api('/notifications?unread_only=true').catch(() => null)
      if (active() && unread) setUnreadCount(unread.length)
    }
  }, () => inform('自动刷新暂时失败，请刷新页面核对最新状态。'))
}

function drawOrders(page, filtered, view, none, action, expanded) {
  const reviewing = view === 'reviews'
  const batchRows = reviewing ? filtered.filter((r) => r.can_review) : (view === 'assigned' || view === 'all')
    ? filtered.filter((r) => r.responsible_id === state.user.id && can('rectify', r.project_id) &&
        ['worker', 'rejected'].includes(r.current_node))
    : []
  const batch = batchRows.length >= 2
  const ready = new Set(batchRows.map((r) => r.detail_id))
  const grouped = view !== 'progress'
  const columns = ['工单 / 明细', '项目', '隐患', '要求', '期限', '当前节点', '操作']
  const detailCells = (r) => [
    batch && ready.has(r.detail_id)
      ? `<label class="check"><input type="checkbox" data-batch-id="${r.detail_id}" aria-label="选择整改明细 #${r.detail_id}">#${r.order_id} / #${r.detail_id}</label>`
      : '#' + r.order_id + ' / #' + r.detail_id,
    pid(r.project_id, r.project_name),
    esc(r.title || '—') + (r.video_event ? `<small class="muted videoInterval">录像 ${videoInterval(r)}</small>` : ''),
    esc(r.requirement),
    date(r.deadline) + (r.overdue ? '<b class="red"> 已逾期</b>' : ''),
    reviewing && r.review_result
      ? `<div class="rectProjectSummary"><span>${esc(r.status_name)}</span><span>${verificationLabel(r)}</span></div>`
      : esc(r.status_name),
    link('detail', r.detail_id, reviewing && !r.can_review ? '查看明细' : action),
  ]
  const selectionLabel = reviewing ? '待审核隐患' : '待上传隐患'
  const openRows = filtered.filter(r => r.current_node !== 'done')
  const reminders = openRows.length ? `<div class="row wrap draftActions">
    ${btn('orderDraft', '催办草稿', 'bell', '', openRows.slice(0, maxBatchItems).map(r => r.detail_id).join(','))}
    <small>${batch ? '优先使用勾选项，未选时取' : '取'}${openRows.length > maxBatchItems ? '前 20' : openRows.length} 项未完成明细</small></div>` : ''
  const batchButtons = reviewing
    ? `<button type="button" class="danger" data-batch-action="reject" disabled>批量驳回</button>
       <button type="button" class="primary" data-batch-action="approve" disabled>${icon('check')}批量通过</button>`
    : `<button type="button" class="primary" data-batch-action="upload" disabled>${icon('cloud-upload')}批量上传整改</button>`
  page.innerHTML = reminders + (batch ? `<div class="split wrap sectionTitle rectBatchBar">
    <label class="check"><input type="checkbox" data-batch-all>${batchRows.length > maxBatchItems ? '选择前 20 条' : '全选'}${selectionLabel}</label>
    <div class="row wrap"><small class="muted" role="status" data-batch-count>已选 0 条</small>
    ${batchButtons}</div>
  </div>` : '') + panel(grouped
    ? groupedOrderTable(filtered, detailCells, ready, batch, reviewing, action, none, expanded)
    : table(columns, filtered.map(detailCells), none))
  page.querySelectorAll('[data-order-toggle]').forEach((button) => {
    button.onclick = () => setOrderExpanded(page, button, button.getAttribute('aria-expanded') !== 'true')
  })
  if (batch) bindBatchSelection(page, batchRows, reviewing)
}

actions.orderDraft = (value) => {
  const checked = [...document.querySelectorAll('[data-batch-id]:checked')].map(el => +el.dataset.batchId)
  return openDraft('reminder', { detail_ids: checked.length ? checked : value.split(',').map(Number) })
}

function groupedOrderTable(rows, detailCells, ready, batch, reviewing, action, none, expanded) {
  if (!rows.length) return empty(none)
  const orders = new Map()
  for (const row of rows) {
    const key = JSON.stringify([row.project_id, row.order_id])
    if (!orders.has(key)) orders.set(key, [])
    orders.get(key).push(row)
  }
  const columns = ['工单', '项目', '隐患', '整改要求', '最近期限', '当前节点', '操作']
  return `<div class="scroll"><table class="rectProjectTable"><thead><tr>${columns.map((label) => `<th>${label}</th>`).join('')}</tr></thead><tbody>${[...orders.values()].map((items, index) => {
    const region = 'rect-order-' + index
    const { project_id: projectId, order_id: orderId } = items[0]
    const projectLabel = projectName(items.find((r) => r.project_name) || items[0])
    const pending = items.filter((r) => r.current_node !== 'done')
    const deadlines = pending.map((r) => r.deadline).filter(Boolean).sort()
    const requirements = [...new Set(items.map((r) => r.requirement).filter(Boolean))]
    const statuses = new Map()
    items.forEach((r) => statuses.set(r.status_name, (statuses.get(r.status_name) || 0) + 1))
    const eligible = items.filter((r) => ready.has(r.detail_id))
    const cells = [
      `<div class="rectProjectName">${batch && eligible.length ? `<input type="checkbox" data-batch-order="${region}" aria-label="选择工单 #${esc(orderId)}（${esc(projectLabel)}）的${reviewing ? '待审核' : '待上传'}隐患${eligible.length > maxBatchItems ? '（前 20 条）' : ''}">` : ''}<b>#${esc(orderId)}</b></div>`,
      pid(projectId, projectLabel),
      `<div class="rectProjectSummary"><b>共 ${items.length} 项隐患</b><small class="muted">${reviewing ? `待你审核 ${eligible.length} 项` : `已完成 ${items.length - pending.length} / ${items.length} 项`}</small></div>`,
      requirements.length === 1 ? esc(requirements[0]) : requirements.length ? `${requirements.length} 项不同要求，展开查看` : '—',
      date(deadlines[0]) + (pending.some((r) => r.overdue) ? '<b class="red"> 有逾期</b>' : ''),
      `<div class="rectProjectSummary">${[...statuses].map(([status, count]) => `<span>${esc(status)} · ${count} 项</span>`).join('')}</div>`,
      `<button type="button" class="link" data-order-toggle data-order-key="${esc(JSON.stringify([projectId, orderId]))}" data-expand-label="${esc(action)}" aria-label="${esc(action)} · 工单 #${esc(orderId)} · ${esc(projectLabel)}" aria-controls="${region}" aria-expanded="${expanded}">${icon('chevron-down')}<span>${expanded ? '收起隐患' : esc(action)}</span></button>`,
    ]
    const detailColumns = ['工单 / 明细', '隐患', '要求', '期限', '当前节点', '操作']
    return `<tr class="rectProjectRow">${cells.map((cell, i) => `<td data-label="${columns[i]}">${cell}</td>`).join('')}</tr>
      <tr class="rectProjectDetails" id="${region}" ${expanded ? '' : 'hidden'}><td colspan="7"><div class="rectProjectItems" role="region" aria-label="工单 #${esc(orderId)}（${esc(projectLabel)}）的隐患明细">${table(detailColumns, items.map((r) => detailCells(r).filter((_, i) => i !== 1)))}</div></td></tr>`
  }).join('')}</tbody></table></div>`
}

function setOrderExpanded(page, button, expanded) {
  $('#' + button.getAttribute('aria-controls'), page).hidden = !expanded
  button.setAttribute('aria-expanded', String(expanded))
  button.querySelector('span').textContent = expanded ? '收起隐患' : button.dataset.expandLabel
}

function bindBatchSelection(page, rows, reviewing) {
  const all = $('[data-batch-all]', page)
  const count = $('[data-batch-count]', page)
  const buttons = [...page.querySelectorAll('[data-batch-action]')]
  const boxes = [...page.querySelectorAll('[data-batch-id]')]
  const orderBoxes = [...page.querySelectorAll('[data-batch-order]')]
  const selection = () => boxes.filter((box) => box.checked)
  function update() {
    const selected = selection().length
    const total = Math.min(boxes.length, maxBatchItems)
    all.checked = boxes.slice(0, total).every((box) => box.checked)
    all.indeterminate = !all.checked && selected > 0
    buttons.forEach((button) => { button.disabled = selected < 2 || selected > maxBatchItems })
    count.textContent = selected > maxBatchItems ? `每次最多提交 ${maxBatchItems} 条` : `已选 ${selected} 条`
    orderBoxes.forEach((box) => {
      const children = [...$('#' + box.dataset.batchOrder, page).querySelectorAll('[data-batch-id]')]
      const checked = children.filter((child) => child.checked).length
      box.checked = checked > 0 && children.slice(0, maxBatchItems).every((child) => child.checked)
      box.indeterminate = checked > 0 && !box.checked
    })
  }
  function revealSelected() {
    page.querySelectorAll('[data-order-toggle]').forEach((button) => {
      if ($('#' + button.getAttribute('aria-controls'), page).querySelector('[data-batch-id]:checked'))
        setOrderExpanded(page, button, true)
    })
  }
  all.onchange = () => {
    boxes.forEach((box, index) => { box.checked = all.checked && index < maxBatchItems })
    update()
    revealSelected()
  }
  orderBoxes.forEach((box) => {
    box.onchange = () => {
      $('#' + box.dataset.batchOrder, page).querySelectorAll('[data-batch-id]').forEach((child, index) => {
        child.checked = box.checked && index < maxBatchItems
      })
      update()
      revealSelected()
    }
  })
  boxes.forEach((box) => { box.onchange = update })
  const byId = new Map(rows.map(r => [r.detail_id, r]))
  buttons.forEach((button) => {
    button.onclick = () => {
      // 接口可能交错返回多个工单，弹窗和配图都沿用分组后的显示顺序。
      const items = selection().map(box => byId.get(Number(box.dataset.batchId)))
      if (reviewing) batchReviewDialog(items, button.dataset.batchAction === 'approve')
      else busy(button, () => batchFeedbackDialog(items))
    }
  })
}

const photoTypes = ['image/jpeg', 'image/png', 'image/webp']

function photoProblem(file) {
  if (!file.size) return `“${file.name}”是空文件，请重新选择。`
  if (file.size > 7 * 1024 * 1024) return `“${file.name}”超过 7 MiB，请压缩后再选。`
  const supported = file.type ? photoTypes.includes(file.type) : /\.(jpe?g|png|webp)$/i.test(file.name)
  if (!supported) return `“${file.name}”格式不支持，请选择 JPG、PNG 或 WebP 照片。`
}

function batchPhotoField(id) {
  return `<div class="rectPhoto">
    <input type="file" name="after_${id}" accept="${photoTypes.join(',')}" hidden>
    <button type="button" data-preview hidden aria-label="放大查看明细 #${id} 的整改后照片">
      <img alt="" loading="lazy" decoding="async">
    </button>
    <div>
      <div class="split wrap">
        <span>整改后照片</span>
        <div class="row">
          <button type="button" class="link" data-pick aria-label="选择照片，明细 #${id}">选择照片</button>
          <button type="button" class="danger" data-remove hidden aria-label="移除明细 #${id} 的照片">移除</button>
        </div>
      </div>
      <small data-filename></small>
      <small class="red" role="alert"></small>
    </div>
  </div>`
}

function bindBatchPhotos(d, items) {
  const picker = $('[data-batch-photos]', d)
  const choose = $('[data-pick-photos]', d)
  const count = $('[data-photo-count]', d)
  const error = $('[data-photo-error]', d)
  const submit = $('[type=submit]', d)
  const checking = new Set()
  const photos = new Map()
  function update() {
    choose.disabled = photos.size === items.length
    count.innerHTML = `${choose.disabled ? icon('circle-check', 16) + ' ' : ''}已选 ${photos.size} / ${items.length} 张`
    error.textContent = ''
    $('.notice', d)?.remove()
  }
  const fields = items.map(({ detail_id: id }) => {
    const input = $(`[name="after_${id}"]`, d)
    const row = input.closest('.rectPhoto')
    const pick = $('[data-pick]', row)
    const remove = $('[data-remove]', row)
    const preview = $('[data-preview]', row)
    const img = $('img', preview)
    const warning = $('[role=alert]', row)
    function setPhoto(file, url) {
      if (photos.has(id)) URL.revokeObjectURL(img.src)
      warning.textContent = ''
      if (file) {
        photos.set(id, file)
        img.src = url || URL.createObjectURL(file)
      } else {
        photos.delete(id)
        img.removeAttribute('src')
      }
      preview.hidden = remove.hidden = !file
      pick.textContent = file ? '更换' : '选择照片'
      pick.setAttribute('aria-label', `${file ? '更换照片' : '选择照片'}，明细 #${id}`)
      $('[data-filename]', row).textContent = file?.name || ''
    }
    pick.onclick = () => input.click()
    input.onchange = async () => {
      const [file] = input.files
      input.value = ''
      if (!file || pick.disabled) return
      const previous = photos.get(id)
      const reason = photoProblem(file)
      if (reason) {
        warning.textContent = reason + (previous ? '已保留原先选择的照片。' : '')
        return
      }
      if (!previous) {
        setPhoto(file)
        update()
        return
      }
      // 更换时先解码候选图片，失败时保留原文件及其预览。
      const candidate = new Image()
      const url = URL.createObjectURL(file)
      checking.add(url)
      submit.disabled = pick.disabled = remove.disabled = true
      pick.textContent = '检查中…'
      warning.textContent = ''
      try {
        candidate.src = url
        await candidate.decode()
        if (!d.open || photos.get(id) !== previous) return
        if (candidate.naturalWidth * candidate.naturalHeight > 20_000_000) {
          warning.textContent = '新照片超过 2000 万像素。已保留原先选择的照片。'
          return
        }
        setPhoto(file, url)
        update()
      } catch {
        if (d.open && photos.get(id) === previous)
          warning.textContent = `无法读取“${file.name}”。已保留原先选择的照片，请重新选择。`
      } finally {
        if (checking.delete(url) && img.src !== url) URL.revokeObjectURL(url)
        submit.disabled = checking.size > 0
        pick.disabled = remove.disabled = false
        pick.textContent = photos.has(id) ? '更换' : '选择照片'
      }
    }
    remove.onclick = () => {
      setPhoto(null)
      update()
      pick.focus()
    }
    preview.onclick = () => openEvidence(`整改明细 #${id} · 整改后照片`, img.src)
    img.onerror = () => {
      const file = photos.get(id)
      if (!file) return
      setPhoto(null)
      warning.textContent = `无法读取“${file.name}”，请重新选择照片。`
      update()
    }
    return { id, setPhoto, img }
  })
  choose.onclick = () => picker.click()
  picker.onchange = () => {
    const files = [...picker.files]
    picker.value = ''
    if (!files.length) return
    const empty = fields.filter(field => !photos.has(field.id))
    if (files.length > empty.length) {
      error.textContent = `还有 ${empty.length} 条隐患缺少照片，本次选了 ${files.length} 张，请重新选择。`
      return
    }
    // 先检查整组文件的格式和大小，跳过某一张会导致后续照片错位。
    for (const file of files) {
      const reason = photoProblem(file)
      if (reason) {
        error.textContent = reason + '本次选择未添加。'
        return
      }
    }
    files.forEach((file, i) => empty[i].setPhoto(file))
    update()
  }
  d.addEventListener('close', () => {
    for (const url of checking) URL.revokeObjectURL(url)
    checking.clear()
    for (const { id, img } of fields) if (photos.has(id)) URL.revokeObjectURL(img.src)
    photos.clear()
  }, { once: true })
  update()
  return photos
}

async function batchFeedbackDialog(items) {
  const field = await modelField({ review: true, batch: true })
  if (!field) return
  const d = dialog(
    '批量上传整改',
    field + (items.some((r) => !r.ai_model) ? '<small>沿用巡检模型时，未记录模型的批次使用系统默认巡检模型。</small>' : '') +
      `<div class="rectPhotoBatch">
        <div class="split wrap">
          <input type="file" accept="${photoTypes.join(',')}" multiple hidden data-batch-photos>
          <button type="button" class="blue" data-pick-photos>${icon('image')}批量选择照片</button>
          <small role="status" data-photo-count></small>
        </div>
        <small>按文件顺序补齐，每条一张，不覆盖已有照片。请逐条核对并填写说明。</small>
        <small>支持 JPG、PNG、WebP，单张最大 7 MiB。</small>
        <small class="red" role="alert" data-photo-error></small>
      </div>` +
      items.map((r) => `<fieldset class="wide rectBatchField"><legend>#${r.detail_id} · ${esc(r.title || '整改明细')}</legend>
        <div><small>${esc(projectName(r))} · 工单 #${r.order_id}${r.video_event ? ' · 录像 ' + videoInterval(r) : ''}</small>
        <small>巡检模型：${esc(modelName(r.ai_model))}</small></div>
        ${batchPhotoField(r.detail_id)}
        ${area('整改说明', 'description_' + r.detail_id, 1500)}
      </fieldset>`).join(''),
    async (values) => {
      const body = new FormData()
      const entries = items.map((r) => {
        const description = values['description_' + r.detail_id].trim()
        const image = photos.get(r.detail_id)
        if (!description) throw Error(`请填写整改明细 #${r.detail_id} 的整改说明。`)
        if (!image) throw Error(`请为整改明细 #${r.detail_id} 选择整改后照片。`)
        body.append('after', image)
        return { detail_id: r.detail_id, round_no: r.round_no, description }
      })
      body.append('entries', JSON.stringify(entries))
      body.append('model', values.model)
      const editor = $('.body', d)
      editor.inert = true
      try {
        await api('/rectification-feedback/batch', body)
      } finally {
        editor.inert = false
      }
      reload()
    },
    `提交 ${items.length} 条整改`,
  )
  const photos = bindBatchPhotos(d, items)
}

function batchReviewDialog(items, approved) {
  if (approved && items.some(r => r.verification?.approval_blocked)) {
    message('所选隐患中有复用巡检原图的反馈，请先驳回并要求重新拍摄。')
    return
  }
  const verb = approved ? '通过' : '驳回'
  const d = dialog(
    `批量${verb}`,
    `<p class="wide">已选 ${items.length} 条隐患。${approved ? '提交后，各条隐患将进入下一流程节点。' : '提交后，所选隐患将退回整改人重新提交。'}</p>
    <div class="wide rectBatchReviewItems">${items.map((r) => `<details>
      <summary>#${r.detail_id} · ${esc(r.title || '整改明细')}　${verificationLabel(r)}</summary>
      <small class="muted">项目 ${esc(projectName(r))} · ${esc(r.status_name)}${r.video_event ? ' · 录像 ' + videoInterval(r) : ''}</small>
      <p>${esc(r.review_description || '暂无整改说明')}</p>
      ${r.review_result ? verificationView(r, kind => `${detailsUrl}${path(r.detail_id)}/evidence/${kind}?round_no=${r.round_no}`) : ''}
      <div class="row wrap">${proof('before', '整改前照片', 0, r.detail_id, r.bbox_pixels)}${proof('after', '整改后照片', r.round_no, r.detail_id)}</div>
    </details>`).join('')}</div>
    ${area('本批审核意见', 'opinion')}`,
    async ({ opinion }) => {
      if (!opinion.trim()) throw Error('请填写本批审核意见。')
      await api('/rectification-reviews/batch', {
        approved,
        opinion: opinion.trim(),
        items: items.map((r) => ({ detail_id: r.detail_id, feedback_id: r.feedback_id, node: r.current_node })),
      })
      reload()
    },
    `确认${verb} ${items.length} 条`,
  )
  d.addEventListener('close', bindEvidence(d), { once: true })
}
export const orders = (ctx) => orderTable(ctx, globalCan('orders') ? 'all' : 'assigned', '整改工单', '暂无分配给你的整改工单', '查看处理')
export const progress = (ctx) => orderTable(ctx, 'progress', '整改进度', '暂无整改进度记录', '查看明细')
export const reviews = (ctx) => orderTable(ctx, 'reviews', '整改审核', '暂无待审核的整改明细', '去审核')
export const batchOrders = (ctx) => orderTable({ ...ctx, id: '' }, 'assigned', '整改工单', '本批次暂无分配给你的整改工单', '查看处理', ctx.id)
export const batchReviews = (ctx) => orderTable({ ...ctx, id: '' }, 'reviews', '整改审核', '本批次暂无待你审核的明细', '去审核', ctx.id)
actions.allOrders = (route) => go(route)
function proof(kind, label, round = 0, detailId = '', box = null) {
  return `<button type="button" class="link" data-action="proof" data-detail-id="${esc(detailId)}" data-box="${esc(JSON.stringify(box))}" data-value="${kind}?round_no=${round}">${label}</button>`
}
actions.proof = async (suffix, b) => {
  const blob = await api(detailsUrl + path(b.dataset.detailId || currentDetail.id) + '/evidence/' + suffix)
  const src = URL.createObjectURL(blob)
  const d = openEvidence(b.textContent, src, JSON.parse(b.dataset.box))
  d.addEventListener('close', () => URL.revokeObjectURL(src))
}
export async function detail({ page, active, id, header }) {
  const r = await api(detailsUrl + path(id))
  if (!active()) return
  currentDetail = r
  const owner = state.user.id === r.responsible_id
  const node = r.current_node
  let buttons = tool('reload', '刷新整改进度', 'refresh-cw')
  if (owner && can('rectify', r.project_id)) {
    if (['worker', 'rejected'].includes(node))
      buttons += btn('feedback', '上传整改', 'cloud-upload', 'primary')
    if (node === 'recheck') buttons += r.rectification_route
      ? btn('recheck', '重试 AI 复核', 'scan-eye')
      : btn('recheck', '发起 AI 复核', 'scan-eye', 'primary')
  } else if (r.can_review ?? (!owner && r.stages.includes(node) && (
    globalCan('reviews') ||
    has(r.project_id, node, ...(node === 'supervisor' ? ['chief_supervisor'] : []))
  ))) {
    buttons += btn('approve', '驳回', '', 'danger', 'no')
    if (!r.feedback.at(-1)?.verification?.approval_blocked)
      buttons += btn('approve', '审核通过', 'check', 'primary', 'yes')
  }
  header('整改明细 #' + r.id, buttons + (node !== 'done' ? btn('orderDraft', '催办草稿', 'bell', '', r.id) : ''))
  page.innerHTML = `${verificationSummary(r.feedback.at(-1))}${workflow(r)}
    <section class="panel padded"><div class="split wrap"><h2>${esc(r.title)}</h2><b class="blue">${esc(stage(node, r.rectification_route))}</b></div>
    ${info({ 项目: projectName(r), 设备: r.equipment_id, 巡检模型: modelName(r.ai_model), 录像时段: videoInterval(r), ...observationInfo(r), 位置: r.location, 证据: r.evidence, ...hazardRules(r), 建议措施: r.rectification, 整改要求: r.requirement, 整改人: r.responsible_name, 截止时间: r.deadline ? date(r.deadline) : null })}
    ${r.can_review_detection ? detectionLink(r.report_source) : ''}
    ${proof('before', '查看整改前照片', 0, r.id, r.bbox_pixels)}</section><h2>反馈与审核记录</h2>
    ${panel(
      r.feedback.length
        ? r.feedback
            .slice()
            .reverse()
            .map(
              (
                f,
              ) => `<article class="entry padded"><h3>第 ${f.round_no} 轮 · ${date(f.created_at)}</h3><p>${esc(f.description)}</p>
    <div class="row">${proof('after', '整改照片', f.round_no)}${f.camera_image ? proof('camera', '设备抓拍', f.round_no) : ''}</div>
    ${f.result ? verificationView(f, kind => `${detailsUrl}${path(r.id)}/evidence/${kind}?round_no=${f.round_no}`) : '<p class="muted">本轮整改证据正在等待复核。</p>'}
    ${r.approvals
      .filter((a) => a.feedback_id === f.id)
      .map((a) =>
        info({
          审核岗位: reviewerName(a.node_code, r.rectification_route),
          审核时间: date(a.created_at),
          审核结果: a.approved ? '通过' : '驳回',
          审核意见: a.opinion,
        }),
      )
      .join('')}</article>`,
            )
            .join('')
        : empty('尚未提交反馈'),
    )}`
  const disposePhotos = bindWorkflow(page)
  if (r.rectification_route && node === 'recheck') {
    let timer
    async function refreshReview() {
      try {
        const updated = await api(detailsUrl + path(id))
        if (active() && updated.current_node !== 'recheck') {
          reload()
          return
        }
      } catch {
        // The refresh button remains available while the connection recovers.
      }
      if (active()) timer = setTimeout(refreshReview, 3000)
    }
    timer = setTimeout(refreshReview, 3000)
    return () => { clearTimeout(timer); disposePhotos?.() }
  }
  return disposePhotos
}
actions.feedback = async () => {
  const { id, rectification_route: route } = currentDetail
  const field = await modelField({ review: true, original: currentDetail.ai_model })
  if (!field) return
  dialog(
    '提交整改反馈',
    field + area('整改说明', 'description', 1500) +
      photo('整改后照片', 'after') +
      photo('同设备最新抓拍（选填）', 'camera', false) +
      `<p>单张最大 7 MiB。${route ? '系统将自动进行 AI 复核，随后交由负责人审核。' : '提交后请在详情中发起 AI 复核。'}</p>`,
    async (v, fd) => {
      if (!v.camera.size) fd.delete('camera')
      await api(detailsUrl + id + '/feedback', fd)
      reload()
    },
    '提交反馈',
  )
}
actions.reviewEvidence = () => {
  const evidence = $('.entry .rectVerification')
  evidence?.focus({ preventScroll: true })
  evidence?.scrollIntoView({ block: 'start' })
}
actions.recheck = async () => {
  const r = currentDetail
  const field = await modelField({ review: true, original: r.ai_model, pending: r.recheck_model })
  if (!field) return
  dialog(
    '发起 AI 复核？',
    field + '系统先校验照片是否复用原图，再比对同一位置并标注证据。需要模型复核时可能产生费用，完成后由人工审核。',
    async ({ model }) => {
      await api(detailsUrl + r.id + '/recheck?feedback_id=' + r.feedback_id, { model })
      reload()
    },
    '确认复核',
  )
}
actions.approve = (value) => {
  const r = currentDetail,
    approved = value === 'yes'
  if (approved && r.feedback.at(-1)?.verification?.approval_blocked) {
    message('本轮复用巡检原图，请驳回并要求重新拍摄。')
    return
  }
  dialog(
    approved ? '通过本轮审核' : '驳回整改反馈',
    (approved ? '<p class="wide">请核对本轮前后照片、证据框和同位置差异，再填写审核意见。</p>' : '') + area('审核意见', 'opinion'),
    async (v) => {
      await api(detailsUrl + r.id + '/approve', {
        ...v,
        approved,
        feedback_id: r.feedback_id,
        node: r.current_node,
      })
      reload()
    },
    approved ? '确认通过' : '确认驳回',
  )
}
let unreadOnly = false
export async function inbox({ page, active, setUnreadCount }) {
  let notes = await api('/notifications')
  if (!active()) return

  page.innerHTML = `<section class="inbox panel" aria-label="站内消息">
    <div class="inboxToolbar">
      <div class="seg" role="group" aria-label="筛选消息">
        <button type="button" data-filter="all" aria-pressed="${!unreadOnly}">全部</button>
        <button type="button" data-filter="unread" aria-pressed="${unreadOnly}">未读</button>
      </div>
      <div class="row wrap inboxActions" role="group" aria-label="批量管理消息">
        <button type="button" data-inbox="selected">选中标为已读</button>
        <button type="button" data-inbox="all">全部标为已读</button>
        <button type="button" data-inbox="clear" class="inboxClear">清除所有已读</button>
      </div>
      <div class="inboxStatus" role="status"></div>
    </div>
    <div class="inboxList"></div>
  </section>`

  const root = $('.inbox', page)
  const list = $('.inboxList', root)
  const status = $('.inboxStatus', root)
  const filters = root.querySelectorAll('[data-filter]')
  const selectedButton = $('[data-inbox="selected"]', root)
  const allButton = $('[data-inbox="all"]', root)
  const clearButton = $('[data-inbox="clear"]', root)
  const selected = new Set()
  let updating = false

  function syncButtons() {
    selectedButton.disabled = updating || !selected.size
    selectedButton.textContent = selected.size ? `选中标为已读（${selected.size}）` : '选中标为已读'
    allButton.disabled = updating || !notes.some((n) => !n.read_at)
    clearButton.disabled = updating || !notes.some((n) => n.read_at)
  }

  function renderList() {
    const unread = notes.filter((n) => !n.read_at)
    setUnreadCount(unread.length)
    const visible = unreadOnly ? unread : notes
    list.innerHTML = visible.length ? visible.map((n) => `<article class="entry inboxEntry">
        ${n.read_at ? '' : `<label class="inboxSelect"><input type="checkbox" value="${n.id}" ${selected.has(n.id) ? 'checked' : ''} aria-label="选择消息：${esc(n.message)}"></label>`}
        <div class="inboxContent">
          <div class="row wrap inboxMeta"><b>${esc(projectName(n))}</b><time datetime="${esc(n.created_at)}">${date(n.created_at)}</time><span class="${n.read_at ? '' : 'inboxUnread'}">${n.read_at ? '已读' : '未读'}</span></div>
          <p>${esc(n.message)}</p>
          <div class="row wrap">${link({ list: 'list', order: 'orders' }[n.event_type] || 'detail', n.object_id, '查看详情')}
            ${n.read_at ? '' : btn('readInboxItem', '标为已读', 'check-check', 'link', n.id)}
          </div>
        </div>
      </article>`).join('') : empty(unreadOnly ? '没有未读消息' : '暂无站内消息')
    syncButtons()
  }

  async function change(url, body, method, resultText) {
    if (updating) return
    updating = true
    $('.notice', page)?.remove()
    syncButtons()
    list.inert = true
    status.textContent = '正在更新消息…'
    try {
      const result = await api(url, body, method)
      const updated = await api('/notifications')
      if (!active()) return
      notes = updated
      const unreadIds = new Set(notes.filter((n) => !n.read_at).map((n) => n.id))
      for (const id of selected) if (!unreadIds.has(id)) selected.delete(id)
      renderList()
      status.textContent = resultText(result)
    } catch (err) {
      if (active()) status.textContent = ''
      throw err
    } finally {
      if (active()) {
        list.inert = false
        updating = false
        syncButtons()
      }
    }
  }

  const marked = ({ updated }) => updated ? `已将 ${Number(updated)} 条消息标为已读。` : '没有需要标为已读的消息。'
  async function mark(body, button) {
    const hadFocus = document.activeElement === button
    try {
      await change('/notifications/read', body, 'POST', marked)
    } catch (err) {
      if (active()) message(err.message, page)
    }
    if (active() && hadFocus && document.activeElement === document.body) {
      const target = button.isConnected && !button.disabled ? button : $('[aria-pressed="true"]', root)
      target.focus({ preventScroll: true })
    }
  }

  for (const button of filters) button.onclick = () => {
    unreadOnly = button.dataset.filter === 'unread'
    for (const filter of filters) filter.setAttribute('aria-pressed', filter === button)
    renderList()
  }
  list.onchange = ({ target }) => {
    if (!target.matches('input[type="checkbox"]')) return
    const id = Number(target.value)
    if (target.checked) selected.add(id)
    else selected.delete(id)
    syncButtons()
  }
  list.onclick = (e) => {
    const button = e.target.closest('[data-action="readInboxItem"]')
    if (button) mark({ ids: [Number(button.dataset.value)] }, button)
  }
  selectedButton.onclick = () => mark({ ids: [...selected] }, selectedButton)
  allButton.onclick = () => mark({}, allButton)
  clearButton.onclick = () => {
    const confirm = dialog('清除所有已读消息？', '<p>已读消息将永久移除，未读消息会保留。</p>',
      () => change('/notifications/read', undefined, 'DELETE', ({ deleted }) =>
        deleted ? `已清除 ${deleted} 条已读消息。` : '没有可以清除的已读消息。'), '清除已读')
    confirm.addEventListener('close', () => {
      if (active() && clearButton.disabled) $('[aria-pressed="true"]', root).focus()
    })
  }
  renderList()
}

const smsTypes = {
  project: '项目创建', list: '发现隐患', order: '整改派单',
  review: '待审核', rejected: '整改退回', done: '整改销项',
  test: '短信试发', trial: '专用模板', verify: '建档验证码', pnvs: '建档验证码',
}
const smsStates = {
  pending: ['待发送', 'clock-3', 'muted'],
  sending: ['提交中', 'send', 'blue'],
  submitted: ['已提交', 'send', 'blue'],
  verified: ['核验通过', 'circle-check', 'green'],
  accepted: ['等待回执', 'clock-3', 'blue'],
  delivered: ['已送达', 'circle-check', 'green'],
  failed: ['发送失败', 'circle-x', 'red'],
  skipped: ['已跳过', 'circle-alert', 'muted'],
  unknown: ['待核对', 'triangle-alert', 'amber'],
}

function smsReason(row) {
  if (row.event_type === 'pnvs' && ['unknown', 'failed'].includes(row.state)) {
    if (row.state === 'failed' && ['Forbidden.NoPermission', 'isv.RAM_PERMISSION_DENY', 'isp.RAM_PERMISSION_DENY'].includes(row.reason)) {
      return '阿里云拒绝发送验证码。请在 RAM 控制台核对当前密钥所属用户的 dypns:SendSmsVerifyCode 发送权限和 dypns:CheckSmsVerifyCode 核验权限。（' + row.reason + '）'
    }
    const tip = row.state === 'unknown' ? '请在号码认证控制台核对发送记录，系统不会自动重发。' : ({
      'isv.BUSINESS_LIMIT_CONTROL': '发送次数已达限制，请稍后重试。',
      'isv.MOBILE_NUMBER_ILLEGAL': '手机号格式有误，请核对接收号码。',
      'isv.VERIFY_SCHEME_NOT_EXIST': '请在号码认证控制台核对认证方案，或留空使用默认方案。',
    }[row.reason] || '请在号码认证控制台核对短信认证服务、赠送签名和模板。')
    return row.reason && row.state === 'failed' ? tip + '（' + row.reason + '）' : tip
  }
  if (row.state === 'unknown') return '请到阿里云核对发送记录，系统不会自动重发。'
  if (row.state !== 'failed') return row.reason
  const hint = {
    'isv.BUSINESS_LIMIT_CONTROL': '发送频率超限，请检查阿里云短信发送限制。',
    'isv.DAY_LIMIT_CONTROL': '已达当日发送上限，请核对阿里云短信限额。',
    'isv.AMOUNT_NOT_ENOUGH': '短信余额不足，请检查阿里云账户或套餐余量。',
    'isv.SMS_TEMPLATE_ILLEGAL': '模板不可用，请核对模板编码和审核状态。',
    'isv.SMS_SIGNATURE_ILLEGAL': '签名不可用，请核对签名名称和审核状态。',
    'isv.TEMPLATE_PARAMS_ILLEGAL': '模板变量不符合要求，请检查变量内容和类型。',
  }[row.reason] || '请在阿里云短信控制台核对这条发送记录。'
  return row.reason ? hint + '（' + row.reason + '）' : hint
}

function smsRecord(row, replies) {
  if (replies) return `<article class="entry smsEntry">
    <div class="row wrap inboxMeta"><b>${esc(row.phone_mask)}</b><time>${date(row.sent_at)}</time></div>
    <p>${esc(row.content)}</p></article>`
  const [status, symbol, color] = smsStates[row.state] || smsStates.unknown
  const reason = smsReason(row)
  const isTrial = row.event_type === 'pnvs' && row.node === 'trial'
  const ref = isTrial ? '' : ['verify', 'pnvs'].includes(row.event_type) ? ' · ' + ({owner: '建设单位', contractor: '施工单位', supervisor: '监理单位'}[row.node] || '参建单位') :
    row.event_type === 'test' ? ' · ' + esc(smsTypes[row.node] || '通知模板') : row.event_type === 'project' ? '' :
    ` · ${row.event_type === 'list' ? '清单' : '工单'} ${esc(row.scope_id)} · ${esc(row.item_count)} 项`
  const time = row.report_at ? '回执于 ' + date(row.report_at) :
    row.submitted_at ? '提交于 ' + date(row.submitted_at) : '登记于 ' + date(row.created_at)
  return `<article class="entry smsEntry">
    <div class="split wrap"><strong>${esc(projectName(row))}</strong>
      <span class="status ${color}">${icon(symbol, 16)}${status}</span></div>
    <p>${isTrial ? '管理员测试' : esc(smsTypes[row.event_type])}${ref}</p>
    <div class="row wrap inboxMeta"><span>${['test', 'verify', 'pnvs'].includes(row.event_type) ? '申请人 ' : ''}${esc(row.real_name || '账号已移除')}</span>
      <span>${esc(row.phone_mask || '无有效手机号')}</span><time>${time}</time></div>
    ${reason ? `<small class="${color}">${esc(reason)}</small>` : ''}
    ${row.biz_id ? `<small>回执编号 ${esc(row.biz_id)}</small>` : ''}
  </article>`
}

function smsNotice(channel, replies) {
  if (!channel.storage) return '短信记录表尚未安装，请在数据库中执行 sms.sql。'
  if (channel.verify_provider === 'pnvs') return '已提交表示阿里云已受理请求。用户输入正确的验证码后显示「核验通过」。'
  if (replies) return channel.SmsUp ? '回复仅供查阅，整改和审核仍在工作台办理。' : '尚未开启手机回复接收，请检查阿里云上行消息队列配置。'
  if (!channel.enabled) return '尚未开启自动通知。建档验证码与单号试发可独立使用。'
  if (!channel.sending) return '短信发送配置不完整，请检查服务端凭据和短信签名。'
  const issues = []
  if (channel.templates.length) issues.push(`${channel.templates.join('、')}缺少短信模板。`)
  if (!channel.SmsReport) issues.push('未开启送达回执接收。')
  return issues.join('') || '阿里云受理后显示“等待回执”，运营商确认后显示“已送达”。'
}

export async function sms({page, active}) {
  let first = await api('/notifications/sms?view=sent&page=1').catch(() => null)
  if (!active()) return
  const pnvs = first ? first.channel.verify_provider === 'pnvs' : null
  page.innerHTML = pnvs === null
    ? `<div class="notice red" role="alert">暂时无法读取短信通道。${btn('reload', '重试', 'refresh-cw', 'link')}</div>`
    : ''
  page.insertAdjacentHTML('afterbegin', `<div class="seg smsChannels" role="group" aria-label="消息类型">
    ${pnvs === null ? '' : `<button type="button" data-channel="sent" aria-pressed="false">${pnvs ? '验证码记录' : '短信发送'}</button>`}
    ${pnvs === false ? '<button type="button" data-channel="replies" aria-pressed="false">手机回复</button>' : ''}
    <button type="button" data-channel="settings" aria-pressed="false">短信设置</button>
  </div>`)
  page.insertAdjacentHTML('beforeend', `<section class="panel padded smsSetup" aria-label="短信设置" hidden></section>
    <section class="panel smsPanel" aria-label="短信记录" hidden>
    <div class="inboxToolbar"><div class="muted" role="status"></div>
      <button type="button" data-sms-test hidden>${icon('send', 16)}试发短信</button>
      <button type="button" data-sms-refresh>${icon('refresh-cw', 16)}刷新</button></div>
    <div class="smsRows"></div>
    <div class="row notePager" aria-label="短信分页" hidden>
      <button type="button" data-sms-page="prev" aria-label="上一页">${icon('chevron-left')}</button>
      <span></span>
      <button type="button" data-sms-page="next" aria-label="下一页">${icon('chevron-right')}</button>
    </div></section>`)
  const panel = $('.smsPanel', page)
  const setup = $('.smsSetup', page)
  const test = $('[data-sms-test]', panel)
  const hint = $('[role=status]', panel)
  const refresh = $('[data-sms-refresh]', panel)
  const rows = $('.smsRows', panel)
  const pager = $('.notePager', panel)
  const prev = $('[data-sms-page=prev]', panel)
  const next = $('[data-sms-page=next]', panel)
  const buttons = page.querySelectorAll('[data-channel]')
  let view = '', current = 1, revision = 0
  async function load(number) {
    const request = ++revision
    const replies = view === 'replies'
    hint.textContent = '正在读取短信记录…'
    refresh.disabled = prev.disabled = next.disabled = true
    try {
      const data = first && view === 'sent' && number === 1 ? first :
        await api('/notifications/sms?view=' + view + '&page=' + number)
      first = null
      if (!active() || revision !== request) return
      current = number
      test.hidden = replies || !data.channel.trial || !data.channel.storage
      hint.textContent = smsNotice(data.channel, replies)
      rows.innerHTML = data.items.length ? data.items.map((r) => smsRecord(r, replies)).join('') :
        empty(replies ? '暂无手机回复' : '暂无发送记录', '', '', replies ? 'inbox' : 'send')
      pager.hidden = number === 1 && !data.has_more
      $('span', pager).textContent = `第 ${number} 页`
      prev.disabled = number === 1
      next.disabled = !data.has_more
    } catch (error) {
      if (!active() || revision !== request) return
      hint.textContent = '读取失败，请刷新重试。'
      rows.innerHTML = empty('无法加载短信记录', error.message, '', 'circle-alert')
      pager.hidden = true
    } finally {
      if (active() && revision === request) refresh.disabled = false
    }
  }
  function showSent(result) {
    if (!active()) return
    if (view === 'sent') load(1)
    else if ($('[data-channel=sent]', page)) $('[data-channel=sent]', page).click()
    else {
      message(`试发号码 ${result.phone_mask}，请刷新短信服务查看记录。`, setup, true)
      return
    }
    message(`试发号码 ${result.phone_mask} · ${(smsStates[result.state] || smsStates.unknown)[0]}。请刷新查看最新回执。`,
      panel, ['accepted', 'delivered'].includes(result.state))
  }
  test.onclick = () => busy(test, () => trialDialog(() => active() && view === 'sent', showSent))
  for (const button of buttons) button.onclick = () => {
    if (view === button.dataset.channel) return
    view = button.dataset.channel
    revision++
    current = 1
    for (const tab of buttons) tab.setAttribute('aria-pressed', tab === button)
    panel.hidden = view === 'settings'
    setup.hidden = view !== 'settings'
    setup.replaceChildren()
    test.hidden = true
    $('.notice', panel)?.remove()
    history.replaceState(null, '', '#sms/' + view)
    if (view !== 'sent') first = null
    const selected = revision
    if (!setup.hidden) smsSettings(setup, () => active() && revision === selected, showSent)
    rows.replaceChildren()
    pager.hidden = true
    if (!panel.hidden) load(1)
  }
  refresh.onclick = () => load(current)
  prev.onclick = () => load(current - 1)
  next.onclick = () => load(current + 1)
  const initial = location.hash.split('/')[1]
  const selectedTab = [...buttons].find(button => button.dataset.channel === initial) || buttons[0]
  selectedTab.click()
}
