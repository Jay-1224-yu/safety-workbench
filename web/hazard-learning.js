import { $, api, area, busy, dialog, esc, field, opt, path, select } from './base.js'

const labels = {
  accepted: '已采纳', false_positive: '已标记误报', missed: '已补标漏报', clear: '已复核无隐患',
}

const coordinates = ['左边', '上边', '右边', '下边']
const localCaptureTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' })

function chooseBox(d, url) {
  const pick = $('[data-box-pick]', d)
  const img = $('img', pick)
  const box = $('[data-selection-box]', pick)
  const status = $('[data-box-status]', d)
  const fields = [...d.querySelectorAll('[data-coordinate]')]
  let first, src
  const pointText = ([x, y]) => `横 ${x}，纵 ${y}`
  const update = () => {
    const [x1, y1, x2, y2] = fields.map(input => Number(input.value))
    box.hidden = fields.some(input => input.value === '') || x1 >= x2 || y1 >= y2
    Object.assign(box.style, { left: x1 / 10 + '%', top: y1 / 10 + '%',
      width: (x2 - x1) / 10 + '%', height: (y2 - y1) / 10 + '%' })
  }
  fields.forEach(input => input.addEventListener('input', update))
  pick.addEventListener('click', (event) => {
    if (!img.complete || !img.naturalWidth || event.detail === 0) return
    const bounds = img.getBoundingClientRect()
    const percent = (n, total) => Math.min(1000, Math.max(0, Math.round(1000 * n / total)))
    const point = [percent(event.clientX - bounds.left, bounds.width), percent(event.clientY - bounds.top, bounds.height)]
    if (!first) {
      first = point
      status.textContent = `第一个角点 ${pointText(point)}，请点对角。`
      return
    }
    const [x, y] = first, [otherX, otherY] = point
    first = null
    const values = [Math.min(x, otherX), Math.min(y, otherY), Math.max(x, otherX), Math.max(y, otherY)]
    fields.forEach((input, i) => { input.value = values[i] })
    update()
    status.textContent = box.hidden ? '选择范围无效，请重新选择两个角点。' : '已标出漏报位置。'
  })
  const submit = $('button[type=submit]', d)
  submit.disabled = true
  d.addEventListener('close', () => { if (src) URL.revokeObjectURL(src) }, { once: true })
  api(url).then(blob => {
    if (!d.open) return
    src = URL.createObjectURL(blob)
    img.onload = () => {
      pick.style.width = `min(100%, ${52 * img.naturalWidth / img.naturalHeight}vh)`
      pick.hidden = false
      submit.disabled = false
      status.textContent = '在原图点选两个对角，或输入边框坐标。'
    }
    img.onerror = () => { status.textContent = '原图无法显示，请返回报告查看。' }
    img.src = src
  }).catch(e => { status.textContent = e.message })
}

function downloadSamples(value, taskId) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `巡检反馈-${taskId}.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function detectionControls(taskId, sourceImage, evidencePhoto, bindEvidence) {
  const endpoint = `/inspection/tasks/${path(taskId)}`
  let state = { reviewable_projects: [], feedback: [], event_index: [], categories: [] }

  const button = (action, label, id = '', selected = false) =>
    `<button type="button" class="link" data-detection-action="${action}"
      data-feedback-id="${esc(id)}"${selected ? ' aria-pressed="true"' : ''}>${label}</button>`

  function matching(detail, image, hazard) {
    return state.feedback.filter(f => f.detail_id === detail && f.image_index === image &&
      (hazard >= 0 ? f.human.hazard_index === hazard : f.human.hazard_index == null))
  }

  function actions(detail, image, hazard, clear) {
    const marks = matching(detail, image, hazard)
    const event = state.event_index.find(e => e.detail_id === detail && e.image_index === image && e.hazard_index === hazard)
    if (hazard >= 0) {
      const mark = marks[0]
      return button('accepted', '采纳', '', mark?.label === 'accepted')
        + button('false_positive', '误报', '', mark?.label === 'false_positive')
        + button('missed', '漏报')
        + (mark?.label === 'false_positive' ? button('reason', mark.human.note ? '修改原因' : '补充原因') : '')
        + (event ? button('related', '跨任务关联', event.hazard_id) : '')
        + (mark ? button('withdraw', '撤回反馈', mark.id) : '')
        + `<small role="status" class="muted">${esc(mark ? labels[mark.label] : '')}</small>`
    }
    const markedClear = marks.some(f => f.label === 'clear')
    return button('missed', '补标漏报')
      + (clear && !markedClear && !marks.length ? button('clear', '复核为无隐患') : '')
      + marks.map(mark => `<span class="row wrap"><small>${esc(labels[mark.label])}${mark.human.note ? ' · ' + esc(mark.human.note) : ''}</small>${button('withdraw', '撤回', mark.id)}</span>`).join('')
      + '<small role="status" class="muted"></small>'
  }

  function markup(device, index, hazard = -1, clear = false) {
    if (!state.reviewable_projects.includes(device.project_id)) return ''
    return `<div class="row wrap detection-actions" data-detection-detail="${device.id}" data-detection-image="${index}"
      data-detection-hazard="${hazard}" data-detection-clear="${Number(clear)}">${actions(device.id, index, hazard, clear)}</div>`
  }

  async function sync() {
    state = await api(endpoint + '/detection-feedback')
  }

  function update(root, detail, index, status) {
    const selector = `[data-detection-detail="${detail}"][data-detection-image="${index}"]`
    root.querySelectorAll(selector).forEach(el => {
      const focus = document.activeElement?.dataset.detectionAction
      el.innerHTML = actions(detail, index, Number(el.dataset.detectionHazard), el.dataset.detectionClear === '1')
      if (focus) el.querySelector(`[data-detection-action="${focus}"]`)?.focus({ preventScroll: true })
      if (status && Number(el.dataset.detectionHazard) < 0) $('[role=status]', el).textContent = status
    })
  }

  async function related(hazardId, detail, index) {
    const url = endpoint + '/hazard-events/' + hazardId
    const data = await api(url)
    const records = (items, linked) => items.map(item => {
      const link = `#task/${path(item.task_id)}/${item.detail_id}/${item.image_index}`
      const photo = evidencePhoto(sourceImage(item.task_id, item.detail_id, item.image_index), '关联巡检原图')
      return `<section class="detection-peer"><div class="row wrap"><a href="${link}" data-peer-link>${esc(item.title)}</a>
        <small class="muted">${esc(localCaptureTime.format(new Date(item.captured_at + 'Z')))}</small></div>
        <p class="muted">${esc(item.location)} · ${esc(item.severity)}风险</p>${photo}
        ${linked ? '' : `<div class="row wrap">
          <button type="button" data-peer="${item.hazard_id}" data-event-decision="link">确认同一隐患</button>
          <button type="button" class="link" data-peer="${item.hazard_id}" data-event-decision="different">不同隐患</button>
        </div>`}</section>`
    }).join('')
    const d = dialog('跨任务关联', `
      <p class="muted">按同一摄像头、固定区域及 12 小时观测窗口查找。确认后各工单继续单独办理。</p>
      <div class="detection-peer">${evidencePhoto(sourceImage(taskId, detail, index), '本次巡检原图')}</div>
      ${data.linked.length ? `<h3>已关联</h3><p class="muted">${data.summary ? `${esc(localCaptureTime.format(new Date(data.summary.first_seen + 'Z')))} 至 ${esc(localCaptureTime.format(new Date(data.summary.last_seen + 'Z')))} · 命中 ${data.summary.observations} 次` : ''}</p>${records(data.linked, true)}
        ${data.can_unlink ? '<button type="button" data-event-decision="unlink">解除本条关联</button>' : ''}` : ''}
      <h3>待核对</h3>${data.candidates.length ? records(data.candidates, false) : '<p class="muted">当前没有待核对的重复隐患。</p>'}`)
    d.addEventListener('close', bindEvidence(d), { once: true })
    d.addEventListener('click', event => {
      if (event.target.closest('[data-peer-link]')) d.close()
      const target = event.target.closest('[data-event-decision]')
      if (!target) return
      busy(target, async () => {
        await api(url, { decision: target.dataset.eventDecision, peer_id: target.dataset.peer ? Number(target.dataset.peer) : null })
        d.close()
        await related(hazardId, detail, index)
      })
    })
  }

  function bind(root) {
    async function clicked(e) {
      const target = e.target.closest('[data-detection-action]')
      if (!target || !root.contains(target)) return
      const action = target.dataset.detectionAction
      await busy(target, async () => {
        if (action === 'export') {
          downloadSamples(await api('/inspection/detection-feedback/export', { task_ids: [taskId] }), taskId)
          return
        }
        const parent = target.closest('[data-detection-detail]')
        const detail = Number(parent.dataset.detectionDetail)
        const index = Number(parent.dataset.detectionImage)
        const hazard = Number(parent.dataset.detectionHazard)
        if (action === 'related') return related(Number(target.dataset.feedbackId), detail, index)
        const url = endpoint + '/detection-feedback/' + detail
        async function save(label, other = {}) {
          const saved = await api(url, { image_index: index, label, ...other })
          state.feedback = [...state.feedback.filter(f => f.id !== saved.id), saved]
          update(root, detail, index, label === 'clear' ? '已保存画面复核' : '')
        }
        if (action === 'withdraw') {
          const id = Number(target.dataset.feedbackId)
          await api(endpoint + '/detection-feedback/withdraw/' + id, {})
          state.feedback = state.feedback.filter(f => f.id !== id)
          update(root, detail, index, '已撤回')
        } else if (action === 'reason') {
          const mark = matching(detail, index, hazard)[0]
          const d = dialog('误报原因', area('误报原因', 'note', 500), async ({ note }) =>
            save('false_positive', { hazard_index: hazard, note }))
          $('textarea', d).required = false
          $('textarea', d).value = mark?.human.note || ''
        } else if (action === 'missed') {
          const options = opt('', '请选择') + state.categories.map(item => opt(item.code, item.name)).join('')
          const d = dialog('补标漏报', `
            <p class="muted" role="status" data-box-status>正在加载巡检原图…</p>
            <button type="button" class="detection-box-pick" data-box-pick aria-label="点选漏报目标的两个对角" hidden>
              <img alt="待补标的巡检原图"><span data-selection-box hidden></span>
            </button>
            <div class="detection-coordinates">${coordinates.map((label, n) => `<label>${label}
              <input name="coordinate${n}" type="number" min="0" max="1000" required data-coordinate></label>`).join('')}</div>
            <div class="detection-fields">${select('隐患类别', 'hazard_code', options)}${field('现场证据', 'note', '', 'required maxlength="500"')}</div>`,
            async values => {
              const bbox = coordinates.map((_, n) => Number(values['coordinate' + n]))
              await save('missed', { hazard_code: values.hazard_code, bbox, note: values.note })
            }, '保存漏报')
          chooseBox(d, sourceImage(taskId, detail, index))
        } else {
          await save(action, hazard < 0 ? {} : { hazard_index: hazard, note: matching(detail, index, hazard)[0]?.human.note || '' })
        }
      })
    }
    root.addEventListener('click', clicked)
    return () => root.removeEventListener('click', clicked)
  }
  return { bind, markup, sync, export: () => state.reviewable_projects.length ? button('export', '导出反馈样本') : '' }
}
