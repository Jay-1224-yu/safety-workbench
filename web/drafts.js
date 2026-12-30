import { $, api, busy, can, check, date, dialog, esc, field, icon, opt, path, projectLabels, select, state } from './base.js'
import { modelName } from './models.js'

const titles = { inspection: '巡检编排', report: '巡检报告', reminder: '整改催办', dispatch: '派单建议' }
const boundary = {
  inspection: '仅供核对，不创建任务或启动抽检。',
  report: '仅含有权查看的已结束批次，下载文件带有草稿标记。',
  reminder: '仅生成催办话术和升级建议，不发送通知、不变更办理状态。',
  dispatch: '只推荐有权办理的人员，不派单、不领取。',
}

const modelSettings = () => `<details class="draftModel"><summary>文字建议 · <span>本地规则</span></summary>
  ${select('补充建议来源', 'model', opt('', '本地规则') +
    ['qwen3.8-flash', 'deepseek-flash'].map(id => opt(id, modelName(id))).join(''), '')}
  <small>选择模型后重新生成，仅发送分类和汇总数字，可能产生调用费用。模型建议需人工核对。</small>
</details>`

async function parameters(kind, initial) {
  if (kind === 'inspection') {
    const configs = (await api('/inspection/configs')).filter(c => c.enabled)
    return `<div class="fields">${field('本次最多抽检（台）', 'capacity', 20, 'required min="1" max="500"', 'number')}
      ${select('沿用设备上限和近期排除', 'config_id', opt('', '不限制每项目台数') +
        configs.map(c => opt(c.id, c.config_name + ' · ' + (c.device_count ? '最多 ' + c.device_count + ' 台' : '不限台数') +
        ' · 排除 ' + c.exclude_recent_days + ' 天')).join(''), '')}</div>
      <details><summary>评分和抽检数量怎么算</summary>
        <p>高风险未销项加 40 分，逾期未销项加 25 分，近 30 天疑似复发加 20 分，近 14 天缺少有效巡检加 15 分。每个因素只计一次。</p>
        <p>60 分起抽一半，30 分起抽四分之一，向上取整。其余项目轮换抽 1 台。优先覆盖重点项目，容量有余时留出轮换名额。固定项目数不参与编排。</p>
      </details>`
  }
  if (kind !== 'report') return ''
  if (initial.task_id) return field('批次内的隐患关键词（可选）', 'subject', '', 'maxlength="60"')
  const projects = (await api('/projects')).filter(p => can('reports', p.project_id))
  const labels = projectLabels(projects)
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
  const dates = `min="1900-01-01" max="${today}"`
  return `<div class="draftFilters">
    ${select('报告类型', 'kind', opt('day', '巡检日报') + opt('week', '巡检周报') + opt('special', '巡检专报'))}
    ${field('<span data-day>统计日期</span>', 'day', today, dates + ' required', 'date')}
    ${select('项目范围', 'project_id', opt('', '全部授权项目') + [...labels].map(([id, name]) => opt(id, name)).join(''), '')}
  </div><div data-special hidden class="fields">
    ${field('起始日期（最多 31 天）', 'start', today, dates, 'date')}
    ${field('隐患关键词（可选）', 'subject', '', 'maxlength="60" placeholder="如施工用电"')}
    <small class="wide">专报请选择项目或填写关键词。</small></div>`
}

function roster(data, input) {
  const staff = new Map(input.staff?.map(p => [p.user_id, p]))
  if (!data.staff.length) return ''
  return `<details><summary>补充工种和当班区域（${data.staff.length} 人）</summary>
    <small>仅用于本次匹配，不保存、不定位。请填写工种名称和现场区域，如电工、东侧。匹配结果不代表资质已核验。</small>
    ${data.staff.map(p => {
      const v = staff.get(p.user_id)
      return `<div data-person="${p.user_id}"><div class="split wrap"><strong>${esc(p.name)} · #${p.user_id}</strong>
        ${p.independent ? check('不在岗', 'away', v?.unavailable ?? false) : '<span class="amber">缺少独立审核人</span>'}</div>
        ${p.independent ? `<div class="fields">${field('工种', 'trade', v?.trade, 'maxlength="48"')}${field('当班区域', 'area', v?.area, 'maxlength="100"')}</div>` : ''}</div>`
    }).join('')}</details>`
}

function criteria(kind, form, initial) {
  const values = Object.fromEntries(new FormData(form))
  if (kind === 'inspection') return { capacity: +values.capacity, config_id: +values.config_id || null }
  if (kind === 'dispatch') return { ...initial, staff: [...form.querySelectorAll('[data-person]:has([name=trade])')].map(row => ({
    user_id: +row.dataset.person, trade: $('[name=trade]', row).value,
    area: $('[name=area]', row).value, unavailable: $('[name=away]', row).checked,
  })) }
  if (kind !== 'report') return initial
  if (initial.task_id) return { ...initial, kind: 'special', subject: values.subject }
  const { kind: type, project_id, day, start, subject } = values
  return { kind: type, day, project_id: project_id || null, ...(type === 'special' ? { start: start || null, subject } : {}) }
}

const editor = (label, text, rows = 4) =>
  `<label class="draftEditor">${esc(label)}<textarea rows="${rows}" data-text>${esc(text)}</textarea></label>`

function plan(data) {
  const selected = data.projects.filter(p => p.count)
  const labels = projectLabels([...data.projects, ...data.excluded])
  const title = `建议抽检 ${selected.length} 个项目、${data.total} 台设备`
  const skipped = [...data.excluded.map(p => [p, '近期已抽检']),
    ...data.projects.filter(p => !p.count).map(p => [p, '超出本次容量'])]
  const content = selected.map(p => {
    const devices = p.devices.map(d => `${d.equipment_id}${d.position ? '（' + d.position + '）' : ''} · ${d.reasons.join('、')} · ${d.last_check ? '上次有效巡检 ' + date(d.last_check) : '暂无有效巡检'}`)
    return `${labels.get(p.project_id)}　${p.score} 分，${p.available} 台中抽 ${p.count} 台\n${p.reasons.join('、')}\n${devices.join('\n')}`
  })
  return `<h3>${data.total ? title : '当前没有可抽检设备'}</h3>
    ${data.total ? editor('抽检计划与依据', content.join('\n\n'), Math.min(13, 4 + 4 * selected.length)) :
      '<p>请核对在建项目、启用设备、媒体来源或近期排除条件。</p>'}
    ${skipped.length ? `<details><summary>未入选项目（${skipped.length}）</summary>${skipped.map(([p, why]) =>
      `<p>${esc(labels.get(p.project_id))} · ${why} · ${esc(p.reasons.join('、'))}</p>`).join('')}</details>` : ''}`
}

function assignments(data) {
  return `<h3>${esc(data.project_name)} · 清单 #${data.list_id}</h3>
    ${data.items.map(i => editor('建议协作工种 · ' + i.trade, i.text, 5)).join('')}`
}

function reminders(data) {
  return (data.skipped ? `<p>已跳过 ${data.skipped} 项已销项明细。</p>` : '') +
    data.groups.map(g => `<div class="draftGroup"><div class="split wrap"><h3>${esc(g.title)}</h3>
      ${data.groups.length > 1 ? `<button type="button" class="link" data-copy-group aria-label="复制${esc(g.title)}${esc(g.label)}话术">${icon('copy', 16)}复制本组</button>` : ''}</div>
      ${editor(g.label + ' · ' + g.target, g.text)}</div>`).join('')
}

export function trendChart(trend) {
  const peak = Math.max(1, ...trend.flatMap(t => [t.found, t.closed]))
  const x = i => trend.length === 1 ? 197 : 32 + i * 322 / (trend.length - 1)
  const y = n => 120 - n * 104 / peak
  const plot = (field, color) => `<g class="${color}" fill="currentColor">
    <polyline fill="none" stroke="currentColor" stroke-width="2" points="${trend.map((t,i) => x(i)+','+y(t[field])).join(' ')}"/>
    ${trend.map((t,i) => field === 'found' ? `<circle r="3.6" cx="${x(i)}" cy="${y(t[field])}"/>` :
      `<rect width="4.5" height="4.5" x="${x(i)-2.25}" y="${y(t[field])-2.25}"/>`).join('')}</g>`
  const ticks = [...new Set([0, Math.floor(peak / 2), peak])]
  const days = [...new Set([0, 1, 2, 3].map(i => Math.round((trend.length - 1) * i / 3)))]
  return `<div class="split wrap draftTrend"><h3>发现与销项趋势</h3>
    <div class="row"><span class="blue">发现</span><span class="green">销项</span><small>单位为项</small></div></div>
    <svg class="draftChart" viewBox="0 0 378 148" role="img" aria-label="发现和销项趋势，逐日数据见下方">
    ${ticks.map(v => `<path d="M28 ${y(v)} H360" stroke="var(--line)"/><text x="23" y="${y(v)+4}" text-anchor="end">${v}</text>`).join('')}
    ${days.map(i => `<text x="${x(i)}" y="141" text-anchor="middle">${trend[i].day.slice(5)}</text>`).join('')}
    ${plot('found', 'blue')}${plot('closed', 'green')}</svg>
    <details><summary>逐日数据（${trend.length} 天）</summary>${trend.map(t =>
      `<div class="split"><span>${t.day}</span><span>发现 ${t.found} 项　销项 ${t.closed} 项</span></div>`).join('')}</details>`
}

function proof(row) {
  const focus = row.image_index == null ? '' : '/' + row.image_index + '/' + row.hazard_index
  const target = '#task/' + path(row.task_id) + '/' + row.device_id + focus
  return `<article><strong>${esc(row.project_name)} · ${esc(row.title)}（${esc(row.severity)}风险）</strong>
    <small>${esc(row.discovered)} · 设备 ${esc(row.equipment_id)} · 隐患 #${row.hazard_id}${row.video ? ' · 录像 ' + esc(row.video) : ''}</small>
    <p>${esc(row.location || '位置待核实')}　${esc(row.evidence)}</p>
    ${row.history.map(h => `<small>${esc(h)}</small>`).join('')}
    <div class="row wrap"><a href="${esc(target)}">核对批次原图</a>
    ${row.detail_id ? `<a href="#detail/${row.detail_id}">工单 #${row.order_id} · 明细 #${row.detail_id} · ${esc(row.stage)}</a>` : ''}</div></article>`
}

function report(data) {
  const c = data.counts
  return `<h3>${data.title} · ${esc(data.period)}</h3>
    <small>${esc(data.scope)}${data.subject ? ' · ' + esc(data.subject) : ''} · 截至 ${esc(data.as_of)}</small>
    <p>${esc(data.summary)}</p>
    <small>巡检 ${c.batches} 批、${c.devices} 台次，失败 ${c.failed} 台次。无法判定 ${c.unclear} 帧，局部可判定 ${c.partial} 帧。
    去重事件 ${c.events} 项，观测命中 ${c.hits} 次。</small>
    ${trendChart(data.trend)}<small>${esc(data.basis)}</small>
    <h3>高频隐患前五类</h3>${data.top.map(t =>
      `<div class="split draftRank"><span>${esc(t.name)}</span><strong>${t.count} 项</strong></div>`).join('') || '<p>本期没有匹配的隐患。</p>'}
    <details><summary>涉及项目（${data.projects.length}）</summary>${esc(data.projects.join('、') || '暂无设备记录')}</details>
    ${data.evidence.length ? `<details><summary>证据链（${data.evidence.length} 项）</summary>${data.evidence.map(proof).join('')}</details>` : ''}`
}

export async function openDraft(kind, initial = {}, title = '') {
  if ((initial.item_ids || initial.detail_ids || []).length > 20) throw Error('每次最多生成 20 项，请减少勾选数量。')
  const version = state.version
  const controls = await parameters(kind, initial)
  if (version !== state.version) return
  const isReport = kind === 'report'
  const d = dialog((title || titles[kind]) + '草稿', `
    <small class="draftBoundary">${boundary[kind]}</small>
    <fieldset data-options>${controls}<div data-roster></div>${modelSettings()}</fieldset>
    <div role="status" data-status></div><div data-preview></div>`, null, '', 'agentDraft')
  const form = $('form', d)
  const body = $('.body', d)
  const settings = $('[data-options]', d)
  const output = $('[data-preview]', d)
  const status = $('[data-status]', d)
  form.insertAdjacentHTML('beforeend', `<footer>
    <button type="submit">重新生成</button>
    ${isReport ? '<button type="button" data-format="docx" disabled>下载 Word</button><button type="button" data-format="pdf" class="primary" disabled>下载 PDF</button>' :
      `<button type="button" data-copy class="primary" disabled>${icon('copy', 17)}<span aria-live="polite">复制草稿</span></button>`}
    </footer>`)
  const refresh = $('button[type=submit]', d)
  const resultButtons = [...d.querySelectorAll('[data-copy], [data-format]')]
  const copyLabel = $('[data-copy] span', d)
  let data, scope, savedNote, copyTimer
  function resetCopyLabel() {
    clearTimeout(copyTimer)
    if (copyLabel) copyLabel.textContent = data?.groups?.length > 1 ? '复制全部' : '复制草稿'
  }
  function enable(ready) {
    if (!ready) resetCopyLabel()
    for (const b of resultButtons) b.disabled = !ready
  }
  function tell(text, problem = false) {
    status.textContent = text
    status.className = problem ? 'red' : 'muted'
    if (text && d.open) status.scrollIntoView({ block: 'nearest' })
  }
  settings.oninput = () => {
    const type = form.elements.kind?.value
    if (type) {
      $('[data-day]', d).textContent = { day: '统计日期', week: '所在周（周一起）', special: '截止日期' }[type]
      $('[data-special]', d).hidden = type !== 'special'
    }
    $('.draftModel span', d).textContent = modelName(form.elements.model.value || '本地规则')
    enable(false)
    output.hidden = true
    status.className = 'muted'
    status.textContent = '范围或设置已修改，请重新生成。'
  }
  const generate = async () => {
    const input = criteria(kind, form, initial)
    const model = form.elements.model.value
    enable(false)
    settings.disabled = true
    output.replaceChildren()
    tell(model ? '正在核对数据并生成文字建议…' : '正在核对数据…')
    try {
      const result = await api('/agents/' + kind + (model ? '?model=' + path(model) : ''), input)
      if (!d.open || state.version !== version) return
      data = result
      scope = input
      const people = $('[data-roster]', d)
      if (kind === 'dispatch') people.innerHTML = roster(data, input)
      $('.draftModel', d).open = false
      const available = data.total !== 0 && data.groups?.length !== 0
      const recover = isReport && savedNote?.scope === JSON.stringify(input)
      const noteLabel = recover ? '已恢复上次补充意见，请核对' :
        data.model ? modelName(data.model) + ' 补充意见（待核实）' : '补充意见（可选）'
      output.innerHTML = { inspection: plan, dispatch: assignments, reminder: reminders, report }[kind](data) +
        (available && (isReport || data.note) ? `<label class="draftEditor">${esc(noteLabel)}
          <textarea name="note" rows="3" maxlength="1500">${esc(recover ? savedNote.text : data.note)}</textarea></label>` : '')
      if (recover) savedNote = null
      output.hidden = false
      resetCopyLabel()
      enable(available)
      body.scrollTop = 0
      tell(data.warning || '', Boolean(data.warning))
    } catch (e) {
      if (kind === 'dispatch') $('[data-roster]', d).replaceChildren()
      tell(e.message, true)
    } finally {
      settings.disabled = false
    }
  }
  d.onsubmit = e => {
    e.preventDefault()
    busy(refresh, generate)
  }
  output.onclick = e => {
    if (e.target.closest('a')) d.close()
    const groupButton = e.target.closest('[data-copy-group]')
    if (groupButton) busy(groupButton, async () => {
      const value = $('[data-text]', groupButton.closest('.draftGroup')).value.trim()
      if (!value) throw Error('请先填写该组话术。')
      try {
        await navigator.clipboard.writeText(value)
        groupButton.textContent = '已复制'
        setTimeout(() => { groupButton.innerHTML = icon('copy', 16) + '复制本组' }, 1800)
      } catch {
        throw Error('当前浏览器不允许复制，请在文案框内手动选取文字。')
      }
    })
  }
  for (const b of resultButtons) {
    b.onclick = async () => {
      if (b.disabled) return
      const note = form.elements.note?.value.trim() || ''
      enable(false)
      refresh.disabled = true
      settings.disabled = true
      b.setAttribute('aria-busy', 'true')
      let ready = true
      try {
        const format = b.dataset.format
        if (!format) {
          const label = kind === 'dispatch' ? data.project_name + ' · 清单 #' + data.list_id :
            kind === 'inspection' ? $('h3', output).textContent : ''
          const texts = [...output.querySelectorAll('[data-text]')].map(t => t.value.trim()).filter(Boolean)
          if (!texts.length) throw Error('请先填写草稿内容。')
          await navigator.clipboard.writeText([label, ...texts, note].filter(Boolean).join('\n\n'))
          // 成功反馈留在固定操作栏，避免长草稿跳回顶部。
          status.textContent = data.warning || ''
          copyLabel.textContent = '复制成功'
          copyTimer = setTimeout(resetCopyLabel, 1800)
        } else {
          const blob = await api('/agents/report/' + format, { scope, revision: data.revision, note })
          if (!d.open || state.version !== version) return
          const a = document.createElement('a')
          a.href = URL.createObjectURL(blob)
          a.download = data.title + '草稿-' + data.period + '.' + format
          a.click()
          setTimeout(() => URL.revokeObjectURL(a.href), 30000)
        }
      } catch (e) {
        if (b.dataset.format) {
          // 只在当前弹窗内保留手写意见。恢复之前按原范围重新鉴权并生成报告。
          const text = form.elements.note?.value
          if (text?.trim() && text !== data.note) savedNote = { scope: JSON.stringify(scope), text }
          output.replaceChildren()
          ready = false
          tell(e.message + (savedNote ? ' 补充意见已暂存，关闭前重新生成原范围报告可恢复。' : ''), true)
          return
        }
        tell(e.name === 'NotAllowedError' || !navigator.clipboard && !b.dataset.format ?
          '当前浏览器不允许复制，请在文案框内手动选取文字。' : e.message, true)
      } finally {
        b.removeAttribute('aria-busy')
        refresh.disabled = false
        settings.disabled = false
        enable(ready)
      }
    }
  }
  await busy(refresh, generate)
}
