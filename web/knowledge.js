import { retrievalPanel, transferFields, transfers, splitFields, selectionPanel } from './knowledge-tools.js'
import {
  $,
  api,
  busy,
  check,
  date,
  empty,
  esc,
  field,
  icon,
  info,
  message,
  opt,
  projectLabels,
  projectName,
  select,
  submit,
} from './base.js'

const kinds = {
  national_standard: '国家标准',
  industry_standard: '行业标准',
  local_standard: '地方标准',
  judgment_standard: '重大隐患判定标准',
  law: '法律法规',
  checklist: '企业检查表',
  case: '历史整改案例',
}
const statusIcons = {
  可检索: 'circle-check',
  原文待核验: 'clock-3',
  未生效: 'calendar-days',
  已过期: 'triangle-alert',
  已停用: 'circle-x',
}
const base = '/ai/knowledge'
const endpoint = base + '/documents'
const options = (values) =>
  Object.entries(values)
    .map(([k, v]) => opt(k, v))
    .join('')
const button = (text, key, symbol = '') =>
  `<button type="button" data-${key}>${symbol ? icon(symbol, 17) : ''}${text}</button>`
const statusText = (r) => r.status || (!r.enabled ? '已停用' : !r.verified ? '原文待核验' : '可检索')
const statusTag = (r) => {
  const value = statusText(r)
  return `<span class="status ${value === '可检索' ? 'green' : value === '已停用' ? 'muted' : 'amber'}">${icon(statusIcons[value], 16)}${esc(value)}</span>`
}
const scope = (r) =>
  [r.project_id && projectName(r), r.org_id && (r.org_name || '单位档案缺失'), r.city, r.district]
    .filter(Boolean)
    .join(' · ') || '全国'
const period = (r) => r.effective_from + ' 至 ' + (r.effective_to || '长期')
const clauseContains = (clause, term, names) =>
  [
    clause.article,
    clause.original_text,
    clause.locator,
    clause.verify,
    ...clause.hazard_codes.flatMap((code) => [code, names.get(code) || '']),
  ]
    .join(' ')
    .toLowerCase()
    .includes(term.toLowerCase())

export async function knowledgeSettings({ page, active, header }) {
  header(
    '规范知识库',
    `<button type="button" class="primary" data-add-document>${icon('cloud-upload', 18)}导入资料</button>`,
  )
  page.innerHTML = `<div class="knowledgeSettings">
    <div data-kb-editor hidden></div>
    <section class="panel padded kbLibrary" aria-label="资料目录">
      <div class="kbFilters">
        <label>查找资料和条款<input type="search" data-kb-search maxlength="120" placeholder="名称、编号、条文或项目"></label>
        ${select('资料类型', 'kind', opt('', '全部类型') + options(kinds), '')}
        ${select(
          '资料状态',
          'status',
          opt('', '全部状态') +
            Object.keys(statusIcons)
              .map((s) => opt(s, s))
              .join(''),
          '',
        )}
      </div>
      <details class="kbRetrieval">
        <summary>${document.body.dataset.demo ? '试查条文' : '检索设置与试查'} <span class="muted" data-kb-summary></span></summary>
        <div data-kb-options></div>
      </details>
      <div class="split wrap kbToolbar"><span class="muted" data-kb-count role="status">正在读取资料…</span>
        <div class="row wrap">${button('清除筛选', 'kb-clear')}${button('刷新', 'kb-reload', 'refresh-cw')}</div>
      </div>
      <div data-knowledge-list></div>
      <div data-kb-pages class="row wrap"></div>
    </section>
    <details class="panel padded kbCases"><summary>销项案例归档与补录</summary>
      <p class="muted">最后一道人工审核通过后自动归档。案例仅供原项目参考，施工企业自查案例同时限定发起单位。已停用案例不会重新归档。</p>
      <div data-case-panel></div>
    </details>
  </div>`
  const input = $('[data-kb-search]', page),
    kind = $('[name=kind]', page),
    status = $('[name=status]', page)
  const list = $('[data-knowledge-list]', page),
    count = $('[data-kb-count]', page),
    pages = $('[data-kb-pages]', page)
  const editor = $('[data-kb-editor]', page)
  const names = new Map()
  let records = [],
    serial = 0,
    current = 0,
    timer,
    query = ''
  const limit = 12
  function show() {
    const rows = records.filter(
      (r) => (!kind.value || r.kind === kind.value) && (!status.value || statusText(r) === status.value),
    )
    current = Math.min(current, Math.max(0, Math.ceil(rows.length / limit) - 1))
    count.textContent = `${rows.length} 份资料 · ${rows.filter((r) => statusText(r) === '可检索').length} 份可检索 · 共 ${rows.reduce((sum, r) => sum + r.clause_count, 0)} 条`
    const visible = rows.slice(current * limit, (current + 1) * limit)
    pages.innerHTML =
      rows.length > limit
        ? `${button('上一页', 'kb-prev')} 第 ${current + 1} / ${Math.ceil(rows.length / limit)} 页 ${button('下一页', 'kb-next')}`
        : ''
    if (pages.childElementCount) {
      const prev = $('[data-kb-prev]', pages),
        next = $('[data-kb-next]', pages)
      prev.disabled = !current
      next.disabled = (current + 1) * limit >= rows.length
      prev.onclick = () => {
        current--
        show()
        input.focus()
      }
      next.onclick = () => {
        current++
        show()
        input.focus()
      }
    }
    list.innerHTML = visible.length
      ? visible
          .map(
            (r) => `<article>
      <details data-knowledge-content="${r.id}">
        <summary>
          <div class="kbSummary">
            <div class="kbTitle"><h3>${esc(r.title)}</h3>
              <p class="muted">${esc([...new Set([kinds[r.kind], r.standard_code, r.version, scope(r)])].join(' · '))}</p>
              ${r.matched_article ? `<p class="kbMatch">匹配条款　${esc(r.matched_article)}</p>` : ''}
            </div>
            <span class="kbAmount">${r.clause_count} 条</span>${statusTag(r)}
            ${icon('chevron-down', 18)}
          </div>
        </summary>
        <div class="kbContent" data-knowledge-content-body></div>
      </details></article>`,
          )
          .join('')
      : query || status.value || kind.value
        ? empty('没有匹配的资料', '请换个关键词或清除筛选条件。', '', 'search')
        : empty('尚未导入资料', '点击“导入资料”添加标准、法规或项目检查表。', '', 'folder-open')
    list.querySelectorAll('[data-knowledge-content]').forEach((details, i) => {
      const record = visible[i],
        body = $('[data-knowledge-content-body]', details)
      let pending = false,
        loaded = false
      async function read() {
        if (pending || loaded || !details.open) return
        pending = true
        body.innerHTML = '<p role="status">正在读取条款原文…</p>'
        try {
          const doc = await api(endpoint + '/' + record.id)
          if (!active() || !details.isConnected) return
          renderDetail(body, { ...record, ...doc }, names, record.matched_article ? query : '', async (text) => {
            if (!active()) return
            await load()
            if (active()) message(text, $('.kbLibrary', page), true)
          })
          loaded = true
        } catch (err) {
          if (!active() || !details.isConnected) return
          const msg =
            err.message === 'Method Not Allowed' ? '当前服务暂不支持查看原文，请更新服务后重试。' : err.message
          body.innerHTML = `<p role="alert">${esc(msg)}</p>${button('重试加载条款', 'clause-retry')}`
          $('[data-clause-retry]', body).onclick = read
        } finally {
          pending = false
        }
      }
      details.ontoggle = read
      if (document.body.dataset.demo && record.standard_code === "DEMO-EDGE") details.open = true
    })
  }
  async function load() {
    clearTimeout(timer)
    const id = ++serial,
      term = input.value.trim()
    count.textContent = '正在读取资料…'
    list.setAttribute('aria-busy', 'true')
    try {
      const rows = await api(endpoint + (term ? '?q=' + encodeURIComponent(term) : ''))
      if (!active() || serial !== id) return
      query = term
      records = rows
      show()
    } catch (err) {
      if (!active() || serial !== id) return
      records = []
      pages.replaceChildren()
      count.textContent = '读取失败'
      list.innerHTML = empty('无法读取知识库', err.message, button('重新加载', 'kb-retry'), 'circle-alert')
      $('[data-kb-retry]', list).onclick = load
    } finally {
      if (serial === id) list.removeAttribute('aria-busy')
    }
  }
  function reset() {
    input.value = kind.value = status.value = ''
    current = 0
    return load()
  }
  const add = $('[data-add-document]')
  add.disabled = true
  const categories = await api(base + '/categories')
  if (!active()) return
  categories.forEach((c) => names.set(c.code, c.name))
  retrievalPanel($('.kbRetrieval', page), names, active)
  input.oninput = () => {
    current = 0
    serial++
    clearTimeout(timer)
    timer = setTimeout(load, 230)
  }
  input.onkeydown = (e) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      load()
    }
  }
  kind.onchange = status.onchange = () => {
    current = 0
    show()
  }
  $('[data-kb-clear]', page).onclick = reset
  $('[data-kb-reload]', page).onclick = () => {
    load()
    if ($('.kbCases', page).open) readCases()
  }
  add.disabled = false
  if (document.body.dataset.demo) add.hidden = true
  add.onclick = () => {
    if (editor.hidden)
      importForm(editor, names, active, async (text) => {
        if (!active()) return
        if (text) await reset()
        if (!active()) return
        editor.hidden = true
        editor.replaceChildren()
        add.focus()
        if (text) message(text, $('.kbLibrary', page), true)
      })
    editor.hidden = false
    $('input[type=file]', editor)?.focus()
    editor.scrollIntoView({ block: 'start' })
  }
  const readCases = casePanel($('[data-case-panel]', page), active, reset)
  $('.kbCases', page).ontoggle = (e) => {
    if (e.target.open) readCases()
  }
  await load()
  return () => clearTimeout(timer)
}

function renderDetail(body, doc, names, initial, refresh) {
  const url = endpoint + '/' + doc.id
  const archived = doc.archived
  const demo = document.body.dataset.demo
  body.innerHTML = `${demo ? '<details class="demoMetadata"><summary>查看适用范围与来源</summary>' : ''}${info({
    适用场景: doc.site_types.join('、'),
    适用范围: scope(doc),
    有效期: period(doc),
    核验记录: archived
      ? '人工审核销项后归档'
      : doc.verified_at
        ? [
            doc.verified_by_name || (doc.system_import ? '系统预置资料' : '核验人档案缺失'),
            date(doc.verified_at),
          ].join(' · ')
        : null,
    来源文本校验值: doc.source_sha256,
  })}
    <div class="row wrap kbActions">
      ${
        archived
          ? '<span class="muted">整改明细按业务权限开放，可在下方查阅归档原文。</span>'
          : `<a href="${esc(doc.source_url)}" target="_blank" rel="noopener noreferrer">查看原文出处</a>`
      }
      <button type="button" data-knowledge-toggle="${doc.id}">${doc.enabled ? '停用资料' : '启用资料'}</button>
    </div>
    <details class="knowledgeSource"><summary>${archived ? '查看归档原文' : '查看入库来源文本'}</summary><pre>${esc(doc.source_text)}</pre></details>
    ${demo ? '</details>' : ''}<label>搜索本资料条款<input type="search" data-clause-search placeholder="条文号、原文或类别" value="${esc(initial)}"></label>
    <p class="muted" data-clause-count role="status"></p><div data-clause-list></div>
    ${
      doc.verified
        ? ''
        : `<form data-verify-document>
      ${check('已逐条核对原文、出处、版本及适用范围，确认允许巡检引用', 'confirmed', false)}
      ${submit('确认核验')}<span class="muted"> 核验会保留当前启停状态。</span></form>`
    }`
  const input = $('[data-clause-search]', body)
  function filter() {
    const values = doc.clauses.filter((c) => clauseContains(c, input.value.trim(), names))
    $('[data-clause-count]', body).textContent = `显示 ${values.length} / ${doc.clause_count} 条`
    $('[data-clause-list]', body).innerHTML = values.length
      ? values
          .map(
            (c) => `<section class="knowledgeClause">
      <div class="split wrap"><h4>${esc(c.article)}</h4><small class="muted">${esc(c.chunk_id)}</small></div>
      <p class="knowledgeQuote">${esc(c.original_text)}</p>
      ${info({ 原文位置: c.locator, 隐患类别: c.hazard_codes.map((code) => code + ' ' + (names.get(code) || '')).join('、'), 现场核查: c.verify })}
    </section>`,
          )
          .join('')
      : '<p class="muted">没有匹配的条款，请更换关键词。</p>'
  }
  input.oninput = filter
  filter()
  const toggle = $('[data-knowledge-toggle]', body)
  toggle.onclick = () =>
    busy(toggle, async () => {
      await api(url, { enabled: !doc.enabled }, 'PATCH')
      await refresh(doc.enabled ? '资料已停用，已有报告保留原引用。' : '资料已启用，请查看核验状态和有效期。')
    })
  const form = $('[data-verify-document]', body)
  if (form) {
    form.elements.confirmed.required = true
    form.onsubmit = (e) => {
      e.preventDefault()
      busy(e.submitter, async () => {
        const result = await api(url + '/verify', {
          source_sha256: doc.source_sha256,
          confirmed: form.elements.confirmed.checked,
        })
        await refresh('已核验原资料，当前状态为“' + result.status + '”。')
      })
    }
  }
}

function casePanel(panel, active, refresh) {
  let version = 0
  return async function read() {
    const id = ++version
    panel.innerHTML = '<p role="status">正在读取待补录案例…</p>'
    try {
      const cases = await api(base + '/closed-cases')
      if (!active() || id !== version) return
      if (!cases.length) {
        panel.innerHTML = '<p class="muted">暂无待补录的已销项案例。</p>'
        return
      }
      const labels = projectLabels(cases)
      panel.innerHTML = `<form data-case-import><p>最近 100 条未归档明细中，每次可选 1 至 50 条。</p>
        <div class="kbCaseRows">${cases.map((c) => check(labels.get(c.project_id) + ' · ' + c.title + ' · 整改明细 ' + c.id, 'case' + c.id, false)).join('')}</div>
        ${submit('补录选中案例')}</form>`
      const form = $('form', panel)
      form.onsubmit = (e) => {
        e.preventDefault()
        busy(e.submitter, async () => {
          const ids = cases.filter((c) => form.elements['case' + c.id].checked).map((c) => c.id)
          if (!ids.length || ids.length > 50) throw Error('请选择 1 至 50 条已销项明细。')
          const result = await api(base + '/closed-cases/import', { detail_ids: ids })
          if (!active()) return
          await Promise.all([read(), refresh()])
          if (active()) message('已补录 ' + result.documents.length + ' 条整改案例。', panel, true)
        })
      }
    } catch (e) {
      if (active() && id === version) {
        panel.innerHTML = `<p role="alert">${esc(e.message)}</p>${button('重试', 'retry-cases')}`
        $('[data-retry-cases]', panel).onclick = read
      }
    }
  }
}

// 文件在提交前只用于预览。扫描件先校对识别结果，再按条号选择可引用的段落。
function importForm(editor, names, active, finish) {
  editor.innerHTML = `<form class="panel padded kbImport" data-knowledge-import>
    <div class="split wrap"><h2>导入资料</h2>${button('返回目录', 'cancel-import', 'arrow-left')}</div>
    ${transferFields}
    <details><summary>下载 JSON 模板和查看隐患编码</summary>
      <p>每个文件对应一个版本。条文片段须完整存在于来源文本。也可省略 clauses，使用独立条号和统一的 hazard_codes、verify。</p>
      ${button('下载导入模板', 'knowledge-template', 'download')}
      <p class="muted">${esc([...names].map(([k, v]) => k + ' ' + v).join('；'))}</p></details>
    <div data-import-preview role="status"></div>
    <fieldset data-draft hidden disabled></fieldset>
    <fieldset data-confirm hidden disabled>
      ${check('已核对条文原文、出处、版本和适用范围，允许巡检引用', 'verified', false)}
      <p class="muted">不勾选将保存为“原文待核验”，可稍后在资料详情中确认。</p>
      ${submit('导入资料')} <span role="status" data-import-result></span>
    </fieldset></form>`
  const form = $('form', editor)
  const preview = $('[data-import-preview]', form),
    draft = $('[data-draft]', form),
    confirm = $('[data-confirm]', form)
  const result = $('[data-import-result]', form),
    back = $('[data-cancel-import]', form)
  let selected, scopes
  const here = () => active() && form.isConnected
  back.onclick = () => {
    transfer.stop()
    finish()
  }
  function hide() {
    selected = null
    draft.replaceChildren()
    for (const group of [draft, confirm]) group.disabled = group.hidden = true
    form.elements.verified.checked = false
    result.textContent = preview.textContent = ''
  }
  const transfer = transfers(form, here, hide, async (doc, filename, valid) => {
    if (Object.hasOwn(doc, 'document')) {
      const parsed = doc.document
      if (!parsed?.title || !parsed.source_text || !Object.hasOwn(kinds, parsed.kind))
        throw Error('请按模板填写标题、类型和来源原文。')
      let project, org
      if (parsed.project_id || parsed.org_id) {
        scopes = scopes || (await api(base + '/scopes'))
        if (!valid()) return
        project = projectLabels(scopes.projects, true).get(String(parsed.project_id))
        org = scopes.organizations.find((o) => o.id === Number(parsed.org_id))?.name
        if (parsed.project_id && !project) throw Error('所属项目档案不存在，请核对导入文件。')
        if (parsed.org_id && !org) throw Error('限定单位档案不存在，请核对导入文件。')
      }
      if (!Array.isArray(parsed.site_types)) throw Error('请按模板填写适用场景。')
      selected = parsed
      preview.innerHTML =
        info({
          资料名称: parsed.title,
          版本: parsed.version,
          资料类型: kinds[parsed.kind],
          条款数量: parsed.clauses?.length || '按独立条号识别',
          出处: parsed.source_url,
        }) +
        info({ 所属项目: project, 限定单位: org }) +
        `<details><summary>核对来源文本和适用范围</summary><pre>${esc(parsed.source_text)}</pre>${info({ 生效日: parsed.effective_from, 失效日: parsed.effective_to, 场景: parsed.site_types.join('、'), 地区: [parsed.city, parsed.district].filter(Boolean).join(' · ') })}</details>`
    } else {
      scopes = scopes || (await api(base + '/scopes'))
      if (!valid()) return
      preview.textContent = doc.total
        ? `已提取第 ${doc.first} 至 ${doc.last} 页，文件共 ${doc.total} 页。${doc.ocr ? '含扫描识别结果，请核对条号、数字和单位。' : ''}`
        : '已提取 Word 段落及表格文字，请核对条文。'
      if (doc.empty_pages?.length)
        preview.textContent += ' 未识别到文字的页码 ' + doc.empty_pages.join('、') + '，请核对原件。'
      draft.disabled = draft.hidden = false
      selected = renderDraft(draft, doc, filename, scopes, names)
    }
    confirm.disabled = confirm.hidden = false
  })
  draft.oninput = () => {
    form.elements.verified.checked = false
  }
  $('[data-knowledge-template]', form).onclick = downloadTemplate
  form.onsubmit = (e) => {
    e.preventDefault()
    if (!selected || confirm.disabled) return
    busy(e.submitter, async () => {
      const body = typeof selected === 'function' ? selected() : { ...selected }
      body.verified = form.elements.verified.checked
      back.disabled = draft.disabled = confirm.disabled = true
      transfer.lock(true)
      result.textContent = '正在导入…'
      try {
        const res = await api(endpoint + '?upload_id=' + transfer.key(), body)
        if (here()) await finish(`已导入 ${res.clause_count} 条，${res.status}。`)
      } catch (error) {
        result.textContent = ''
        if (here()) message(error.message, form)
      } finally {
        back.disabled = confirm.disabled = false
        draft.disabled = draft.hidden
        transfer.lock(false)
      }
    })
  }
}

function renderDraft(draft, doc, filename, scopes, names) {
  const labels = projectLabels(scopes.projects, true)
  const projects = opt('', '不限项目') + [...labels].map(([k, v]) => opt(k, v)).join('')
  const orgs = opt('', '不限单位') + scopes.organizations.map((o) => opt(o.id, o.name)).join('')
  const source = doc.total ? `PDF 第 ${doc.first} 至 ${doc.last} 页` : 'Word 正文'
  draft.innerHTML = `<div class="fields">
    ${field('资料名称', 'title', filename.replace(/\.[^.]+$/, ''), 'required maxlength="255"')}
    ${select('资料类型', 'kind', options(kinds))}
    ${field('标准或档案编号', 'standard_code', '', 'required maxlength="120"')}
    ${field('发布版本', 'version', '', 'required maxlength="80"')}
    ${field('生效日期', 'effective_from', '', 'required', 'date')}
    ${field('失效日期（选填）', 'effective_to', '', '', 'date')}
    ${field('原文或档案网址', 'source_url', '', 'required maxlength="1000" placeholder="https://"', 'url')}
    ${field('原文位置', 'locator', source, 'required maxlength="160"')}
    ${select('所属项目', 'project_id', projects, '')}${select('限定单位', 'org_id', orgs, '')}
    ${field('适用市', 'city', '', 'maxlength="100" placeholder="地方标准必填"')}
    ${field('适用区县', 'district', '', 'maxlength="100" placeholder="选填"')}
    </div>
    <p class="muted">企业检查表和整改案例须选项目，企业自查资料请同时限定单位。</p>
    <div class="row wrap">适用场景${scopes.sites.map((s) => check(s, s, s !== '其他施工')).join('')}</div>
    ${splitFields}
    <label>隐患类别（可多选）<select name="hazards" multiple size="6" required>${[...names].map(([code, name]) => opt(code, code + ' ' + name)).join('')}</select></label>
    <label>现场核查条件<textarea rows="2" required name="verify" maxlength="1000" placeholder="填写适用条件和现场需要核实的事实"></textarea></label>`
  const form = draft.form,
    f = form.elements
  function scopeRules() {
    f.project_id.required = ['case', 'checklist'].includes(f.kind.value)
    f.city.required = f.kind.value === 'local_standard' || !!f.district.value.trim()
    f.effective_to.min = f.effective_from.value
  }
  f.kind.onchange = f.district.oninput = f.effective_from.oninput = scopeRules
  const getClauses = selectionPanel(draft, doc)
  return () => {
    const site_types = scopes.sites.filter((s) => f[s].checked)
    if (!site_types.length) throw Error('请选择至少一个适用场景。')
    const clauses = getClauses()
    const values = Object.fromEntries(
      [
        'kind',
        'title',
        'version',
        'standard_code',
        'source_url',
        'source_text',
        'effective_from',
        'effective_to',
        'project_id',
        'org_id',
        'city',
        'district',
      ].map((k) => [k, f[k].value.trim() || null]),
    )
    return { ...values, site_types, clauses }
  }
}

function downloadTemplate() {
  const example = {
    kind: 'national_standard',
    title: '填写标准全称',
    standard_code: '填写标准编号',
    version: '填写发布版本',
    source_url: 'https://example.org/replace-with-source',
    effective_from: '2026-01-01',
    site_types: ['房建施工'],
    source_text: '填写来源原文，条款片段必须完整存在于此处。',
    clauses: [
      {
        article: '填写真实条文号',
        original_text: '填写来源原文，条款片段必须完整存在于此处。',
        locator: '填写页码或章节',
        hazard_codes: ['PPE001'],
        verify: '填写现场需核实的适用条件',
      },
    ],
  }
  const url = URL.createObjectURL(new Blob([JSON.stringify(example, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = '知识库导入模板.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
