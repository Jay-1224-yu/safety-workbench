import { $, api, busy, esc, field, info, opt, projectLabels, select, submit } from './base.js'
import { modelName } from './models.js'

const base = '/ai/knowledge'
const uploads = base + '/uploads'
const methods = { hybrid: '混合检索', keyword: '关键词检索', vector: '向量检索' }
const strategies = { structure: '按章节和条款', article: '按条文编号', paragraph: '按段落', fixed: '按固定字数' }
const jobNames = {
  uploading: '等待续传',
  uploaded: '等待解析',
  queued: '排队中',
  processing: '正在解析',
  ready: '可校对',
  failed: '解析失败',
}
const fromMap = (items, selected) =>
  Object.entries(items)
    .map(([k, v]) => opt(k, v, k === selected))
    .join('')
const button = (key, title) => `<button type="button" data-${key}>${title}</button>`
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

export function retrievalPanel(panel, names, active) {
  const output = $('[data-kb-options]', panel),
    subtitle = $('[data-kb-summary]', panel)
  let serial = 0
  async function load() {
    const request = ++serial
    output.innerHTML = '<p role="status">正在检查本地向量模型…</p>'
    try {
      const config = await api(base + '/retrieval')
      if (!active() || serial !== request) return
      const label = () => {
        const model = config.models.find((o) => o.id === config.model)
        subtitle.textContent =
          methods[config.method] +
          (config.method === 'keyword' ? '' : ' · ' + model.name + (model.available ? '' : '（离线）'))
      }
      label()
      const scopes = await api(base + '/scopes')
      if (!active() || serial !== request) return
      const projects =
        opt('', '通用资料') + [...projectLabels(scopes.projects, true)].map(([id, name]) => opt(id, name)).join('')
      const orgs = opt('', '不限单位的资料') + scopes.organizations.map((o) => opt(o.id, o.name)).join('')
      const choices =
        opt('', '跟随本次巡检') +
        config.citation_models.map((m) => opt(m, modelName(m), m === config.citation_model)).join('')
      output.innerHTML = `<form class="kbConfig">
        <div class="kbThree">
          ${select('检索方式', 'method', fromMap(methods, config.method))}
          ${select('本地向量模型', 'model', config.models.map((m) => opt(m.id, m.name + (m.available ? '' : '（离线）'), m.id === config.model)).join(''))}
          ${select('引用选择模型', 'citation_model', choices, '')}
        </div>
        <p class="muted" data-kb-note></p>
        <div class="row wrap">${submit('保存巡检设置')}${button('kb-reconnect', '重新加载')}<span role="status" data-kb-saved></span></div>
        <p class="muted">保存后对后续巡检生效。试查只使用当前选择，不调用引用选择模型。</p>
      </form>
      <form class="kbTrial">
        <h3>条文试查</h3>
        <div class="kbThree">
          ${select('施工场景', 'site', scopes.sites.map((s) => opt(s, s === '其他施工' ? '其他施工' : s, s === '房建施工')).join(''))}
          ${select('隐患类别', 'hazard_code', opt('', '全部类别') + [...names].map(([k, v]) => opt(k, v)).join(''), '')}
          ${select('适用项目', 'project_id', projects, '')}
          ${select('适用单位', 'org_id', orgs, '')}
          <label class="kbQuery">现场描述<input name="query" required maxlength="500" placeholder="例如 工人头部没有防护"></label>
        </div>
        ${submit('试查条文', '')}<div data-kb-hits role="status"></div>
      </form>`
      const form = $('.kbConfig', output),
        f = form.elements,
        trial = $('.kbTrial', output)
      if (document.body.dataset.demo) {
        form.hidden = true
        trial.elements.project_id.value = 'DEMO-A'
        trial.elements.hazard_code.value = 'EDG001'
        trial.elements.query.value = '楼层临边的护栏存在缺口'
      }
      const saved = $('[data-kb-saved]', output),
        hits = $('[data-kb-hits]', output)
      let change = 0
      function note() {
        const model = config.models.find((o) => o.id === f.model.value)
        f.model.disabled = f.method.value === 'keyword'
        const hint =
          f.method.value === 'keyword'
            ? '按条文和核查条件中的关键词匹配。'
            : (f.method.value === 'hybrid'
                ? '合并关键词与语义排名。本地模型不可用时改用关键词。'
                : '按语义相似度排序。本地模型离线时会提示待核实。') +
              ' ' +
              (model.available
                ? `已缓存 ${model.cached} 条向量，缺少的向量会在检索时补齐。`
                : '请启动本机 Ollama 并重新加载。')
        $('[data-kb-note]', output).textContent = hint
      }
      function clear() {
        change++
        hits.replaceChildren()
      }
      form.onchange = () => {
        clear()
        note()
        saved.textContent = '尚未保存'
      }
      trial.oninput = clear
      note()
      $('[data-kb-reconnect]', form).onclick = load
      form.onsubmit = (e) => {
        e.preventDefault()
        const body = {
          method: f.method.value,
          model: f.model.value,
          citation_model: f.citation_model.value || null,
          revision: config.revision,
        }
        busy(e.submitter, async () => {
          saved.textContent = '正在验证并保存…'
          Array.from(form.elements).forEach((el) => (el.disabled = true))
          try {
            const result = await api(base + '/retrieval', body, 'PUT')
            Object.assign(config, result)
            label()
            saved.textContent = '已保存，后续巡检使用此设置。'
          } catch (error) {
            saved.textContent = error.message
          } finally {
            Array.from(form.elements).forEach((el) => (el.disabled = false))
            note()
          }
        })
      }
      trial.onsubmit = (e) => {
        e.preventDefault()
        const data = Object.fromEntries(new FormData(trial))
        for (const k of ['hazard_code', 'project_id', 'org_id']) if (!data[k]) data[k] = null
        const id = ++change
        busy(e.submitter, async () => {
          hits.textContent = '正在检索，首次使用模型需要加载向量…'
          try {
            const trace = await api(base + '/search', { ...data, method: f.method.value, model: f.model.value })
            if (!active() || id !== change) return
            hits.innerHTML =
              `<p>${esc(trace.algorithm)} · ${trace.candidates.length} 条候选</p>` +
              (trace.warning ? `<p role="alert">${esc(trace.warning)}</p>` : '') +
              (trace.candidates.length
                ? trace.candidates
                    .map(
                      (c) => `<section class="knowledgeClause"><h4>${esc(c.name)} · ${esc(c.article)}</h4>
              <p class="knowledgeQuote">${esc(c.original_text)}</p>
              <p class="muted">${esc(c.source_locator)} · 排序分值 ${esc(c.score)}</p>
              <p>现场核查　${esc(c.verify)}</p></section>`,
                    )
                    .join('')
                : `<p>${esc(trace.reason)}</p>`)
          } catch (error) {
            if (id === change) hits.textContent = error.message
          }
        })
      }
      if (document.body.dataset.demo && active()) {
        panel.open = true
        trial.requestSubmit()
      }
    } catch (error) {
      if (active() && request === serial) {
        output.innerHTML = `<p role="alert">${esc(error.message)}</p>${button('kb-try-again', '重试')}`
        $('[data-kb-try-again]', output).onclick = load
      }
    }
  }
  load()
}

export const transferFields = `
  <div data-kb-tasks hidden></div>
  <div class="kbUploadOptions">
    ${select('PDF 解析范围', 'range', opt('whole', '自动解析整本') + opt('range', '指定连续页码'))}
    <div data-pages hidden class="kbPageRange">
      ${field('起始页', 'first', 1, 'min="1" max="5000"', 'number')}
      ${field('结束页', 'last', '', 'min="1" max="5000" placeholder="至末页"', 'number')}
    </div>
  </div>
  <label>选择资料文件<input type="file" name="document" accept=".json,.pdf,.docx"></label>
  <p class="muted">PDF、DOCX 最大 128 MB，JSON 最大 8 MB。选好文件即开始上传。中断后重新选择原文件即可续传，未导入的任务保留 7 天。</p>
  <div class="kbTransfer" hidden>
    <div class="split wrap"><strong data-transfer-name></strong><span data-transfer-state role="status"></span></div>
    <progress max="100" aria-label="文件处理进度"></progress>
    <div class="row wrap">${button('kb-pause', '暂停上传')}${button('kb-resume', '继续上传')}${button('read-pages', '按当前页码重新解析')}</div>
  </div>`

const sha = async (blob) => {
  const bytes = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
  return Array.from(new Uint8Array(bytes), (x) => x.toString(16).padStart(2, '0')).join('')
}
const amount = (n) => (n / 1024 / 1024).toFixed(2) + ' MB'
function progressText(job) {
  if (job.state === 'uploading') return amount(job.received) + ' / ' + amount(job.file_size)
  if (job.state === 'processing' && job.total_pages)
    return `已解析 ${job.processed} / ${(job.last_page || job.total_pages) - job.first_page + 1} 页`
  return jobNames[job.state]
}

export function transfers(form, here, clear, apply) {
  const file = form.elements.document,
    preview = $('[data-import-preview]', form),
    tasks = $('[data-kb-tasks]', form)
  const progress = $('.kbTransfer', form),
    bar = $('progress', progress),
    status = $('[data-transfer-state]', form)
  const pause = $('[data-kb-pause]', form),
    resume = $('[data-kb-resume]', form),
    range = $('[data-pages]', form)
  const reparse = $('[data-read-pages]', form),
    f = form.elements
  let revision = 0,
    current,
    chosen,
    paused = false,
    listId = 0
  const valid = (id) => here() && id === revision
  function display(job) {
    current = job
    progress.hidden = false
    $('[data-transfer-name]', form).textContent = job.filename
    const total = (job.last_page || job.total_pages) - job.first_page + 1
    if (job.state === 'uploading') bar.value = (job.received / job.file_size) * 100
    else if (job.state === 'ready') bar.value = 100
    else if (job.state === 'processing' && total > 0) bar.value = (job.processed / total) * 100
    else bar.removeAttribute('value')
    status.textContent = progressText(job)
    pause.hidden = job.state !== 'uploading' || paused || !chosen
    resume.hidden = job.state !== 'uploading' || !paused || !chosen
    reparse.hidden = job.extension !== '.pdf' || !['ready', 'failed'].includes(job.state)
    resume.textContent = '继续上传'
  }
  async function list() {
    const count = ++listId
    try {
      const rows = await api(uploads)
      if (!here() || listId !== count) return
      const items = rows.filter((r) => r.id !== current?.id)
      tasks.hidden = !items.length
      tasks.innerHTML =
        '<div class="split wrap"><h3>上次的任务</h3>' +
        button('refresh-tasks', '刷新任务') +
        '</div>' +
        items
          .map(
            (
              r,
              i,
            ) => `<div class="kbTask"><span><strong>${esc(r.filename)}</strong><small class="muted">${esc(progressText(r))}</small></span>
          <button type="button" data-open-job="${i}">${r.state === 'uploading' ? '选择原文件' : r.state === 'failed' ? '重试解析' : r.state === 'ready' ? '校对' : '查看进度'}</button>
          <button type="button" data-remove-job="${i}">移除</button></div>`,
          )
          .join('')
      $('[data-refresh-tasks]', tasks).onclick = list
      tasks.querySelectorAll('[data-remove-job]').forEach(
        (el) =>
          (el.onclick = () =>
            busy(el, async () => {
              const job = items[Number(el.dataset.removeJob)]
              if (el.textContent !== '确认移除') {
                el.textContent = '确认移除'
                return
              }
              await api(uploads + '/' + job.id, undefined, 'DELETE')
              await list()
            })),
      )
      tasks.querySelectorAll('[data-open-job]').forEach(
        (el) =>
          (el.onclick = () => {
            const job = items[Number(el.dataset.openJob)]
            file.value = ''
            if (job.state === 'uploading') {
              preview.textContent = '请选择原文件「' + job.filename + '」，将校验内容后继续。'
              file.click()
              return
            }
            f.range.value = job.first_page !== 1 || job.last_page ? 'range' : 'whole'
            f.first.value = job.first_page
            f.last.value = job.last_page || ''
            toggleRange()
            start(null, job)
          }),
      )
    } catch (error) {
      if (here()) {
        tasks.hidden = false
        tasks.textContent = error.message
      }
    }
  }
  const toggleRange = () => {
    range.hidden = f.range.value !== 'range'
  }
  f.range.onchange = toggleRange
  function requested(job) {
    return job.extension === '.pdf' && f.range.value === 'range'
      ? { first: Number(f.first.value || 1), last: f.last.value ? Number(f.last.value) : null }
      : {}
  }
  async function start(source, existing, again = false) {
    const id = ++revision
    clear()
    chosen = source
    current = existing
    paused = false
    progress.hidden = true
    let job = existing
    try {
      if (source) {
        if (!source.size || source.size > (/\.json$/i.test(source.name) ? 8 : 128) * 1024 * 1024)
          throw Error('文件为空或超过大小限制。')
        if (!crypto.subtle) throw Error('请从本机地址打开工作台后再上传。')
        preview.textContent = '正在核对文件和已上传进度…'
        const digest = await sha(source)
        if (!valid(id)) return
        job = await api(uploads, { filename: source.name, size: source.size, digest })
        if (!valid(id)) return
        preview.textContent = ''
        display(job)
        list()
        const size = job.chunk_size
        while (job.received < source.size) {
          if (!valid(id) || paused) return
          const piece = source.slice(job.received, job.received + size)
          const hash = await sha(piece),
            data = new FormData()
          data.set('file', piece, 'part')
          const url = uploads + '/' + job.id + '/chunk?offset=' + job.received + '&digest=' + hash
          for (let attempt = 0; attempt < 3; attempt++) {
            if (!valid(id) || paused) return
            try {
              job = await api(url, data, 'PUT')
              break
            } catch (err) {
              if (attempt === 2) throw err
              status.textContent = '连接中断，准备重试…'
              await delay(700 * (attempt + 1))
            }
          }
          if (!valid(id)) return
          display(job)
        }
      }
      if (!valid(id) || !job) return
      display(job)
      list()
      if (again || ['uploaded', 'failed'].includes(job.state) || (source && job.state === 'ready')) {
        job = await api(uploads + '/' + job.id + '/parse', requested(job))
      }
      while (valid(id) && ['queued', 'processing'].includes(job.state)) {
        display(job)
        await delay(800)
        if (!valid(id)) return
        job = await api(uploads + '/' + job.id)
      }
      if (!valid(id)) return
      display(job)
      if (job.state !== 'ready') throw Error(job.error_message || '任务尚未就绪，请稍后重试。')
      const doc = await api(uploads + '/' + job.id + '/result')
      if (valid(id)) await apply(doc, job.filename, () => valid(id))
    } catch (error) {
      if (!valid(id)) return
      preview.textContent = error.message
      pause.hidden = true
      if (job) {
        resume.hidden = false
        resume.textContent = job.state === 'uploading' ? '继续上传' : '重试'
        bar.value = (job.received / job.file_size) * 100
      }
    }
  }
  pause.onclick = () => {
    paused = true
    revision++
    display(current)
    status.textContent = '已暂停 · ' + progressText(current)
  }
  resume.onclick = () => start(current?.state === 'uploading' ? chosen : null, current)
  reparse.onclick = () => start(null, current, true)
  file.onchange = () => {
    const source = file.files[0]
    if (source) start(source, null)
  }
  list()
  return {
    key: () => current?.id,
    stop: () => {
      revision++
      listId++
    },
    lock: (value) =>
      form
        .querySelectorAll(
          'input[type=file],[data-kb-tasks] button,.kbTransfer button,.kbUploadOptions input,.kbUploadOptions select',
        )
        .forEach((el) => (el.disabled = value)),
  }
}

export const splitFields = `
  <h3>切分与校对</h3>
  <div class="kbThree">
    ${select('切分方式', 'split_method', fromMap(strategies, 'structure'))}
    ${field('每段最多字符数', 'split_size', 900, 'required min="80" max="6000"', 'number')}
    ${field('相邻片段重叠字符数', 'split_overlap', 0, 'min="0" max="500"', 'number')}
  </div>
  <p class="muted" data-split-hint></p>
  <details><summary>校对来源文本</summary>
  <textarea aria-label="校对来源文本" name="source_text" rows="9" maxlength="3000000"></textarea></details>
  <div class="row wrap">${button('split-source', '重新切分')}<span role="status" data-split-count></span></div>
  <div class="kbChoose">
    <label>筛选待导入片段<input type="search" data-filter-parts placeholder="章节、条文号或原文"></label>
    <div class="row wrap">${button('choose-all', '选择全部')}${button('choose-none', '清除选择')}</div>
  </div>
  <div data-parts></div>
  <div class="row wrap" data-part-pager></div>
  <p class="muted">所选片段共用下方的隐患类别和核查条件。不同章节可分别选择并导入，或用 JSON 模板逐条指定。</p>`

export function selectionPanel(draft, doc) {
  const form = draft.form,
    f = form.elements
  const panel = $('[data-parts]', draft),
    note = $('[data-split-count]', draft),
    pager = $('[data-part-pager]', draft)
  const filter = $('[data-filter-parts]', draft),
    all = $('[data-choose-all]', draft),
    none = $('[data-choose-none]', draft)
  const hints = {
    structure: '识别章、节、条和分项，保留上级标题与跨页位置。超长条文优先在句末分段。',
    article: '按行首条号切分，如“第二十八条”或“3.1.4”。',
    paragraph: '按非空文本行切分，适合逐项列出的检查表。',
    fixed: '按字符数切分，重叠可设为 0 至 500，且最多为段长的一半。',
  }
  let parts = [],
    page = 0,
    serial = 0
  const limit = 20
  f.source_text.value = doc.source_text
  function invalidate() {
    serial++
    parts = []
    page = 0
    f.verified.checked = false
    panel.replaceChildren()
    pager.replaceChildren()
    all.disabled = none.disabled = true
    note.textContent = '内容或位置已变化，请重新切分。'
  }
  function count() {
    note.textContent = `共 ${parts.length} 段，已选 ${parts.filter((p) => p.take).length} 段`
  }
  function visible() {
    const term = filter.value.trim().toLowerCase()
    return term
      ? parts.filter((p) => [p.article, p.locator, p.original_text].join(' ').toLowerCase().includes(term))
      : parts
  }
  function show() {
    if (!parts.length) return
    const matched = visible()
    const rows = matched.slice(page * limit, (page + 1) * limit)
    all.textContent = filter.value.trim() ? '选择匹配项' : '选择全部'
    none.textContent = filter.value.trim() ? '取消匹配项' : '清除选择'
    all.disabled = none.disabled = !matched.length
    panel.innerHTML = rows.length
      ? rows
          .map(
            (p) => `<div class="kbPart">
      <label class="check"><input type="checkbox" name="take${p.index}" ${p.take ? 'checked' : ''}>${esc(p.article)} · ${Array.from(p.original_text).length} 字</label>
      <small class="muted">${esc(p.locator)}${p.number_review ? ' · 条号分隔符已整理，请核对' : ''}</small>
      <p>${esc(p.original_text.slice(0, 86))}${p.original_text.length > 86 ? '…' : ''}</p>
      <details><summary>核对条号和原文</summary>${field('条文号或检查项', 'article' + p.index, p.article, 'maxlength="120"')}
        <pre>${esc(p.original_text)}</pre></details></div>`,
          )
          .join('')
      : '<p>没有匹配的片段。</p>'
    for (const p of rows) {
      f['take' + p.index].onchange = (e) => {
        p.take = e.target.checked
        count()
      }
      f['article' + p.index].oninput = (e) => {
        p.article = e.target.value
      }
    }
    pager.innerHTML =
      matched.length > limit
        ? `${button('part-prev', '上一页')} 第 ${page + 1} / ${Math.ceil(matched.length / limit)} 页 ${button('part-next', '下一页')}`
        : ''
    if (pager.childElementCount) {
      const prev = $('[data-part-prev]', pager),
        next = $('[data-part-next]', pager)
      prev.disabled = page === 0
      next.disabled = (page + 1) * limit >= matched.length
      prev.onclick = () => {
        page--
        show()
      }
      next.onclick = () => {
        page++
        show()
      }
    }
    panel.scrollTop = 0
    count()
  }
  async function split() {
    invalidate()
    const id = serial
    const method = f.split_method.value,
      source_text = f.source_text.value
    const fixed = method === 'fixed'
    f.split_overlap.closest('label').hidden = !fixed
    f.split_overlap.disabled = !fixed
    const original = source_text === doc.source_text && f.locator.value === f.locator.defaultValue
    $('[data-split-hint]', draft).textContent =
      hints[method] + (doc.total && !original ? ' 原文或位置已编辑，分段使用填入的原文位置。' : '')
    filter.value = ''
    note.textContent = '正在切分…'
    try {
      if (!source_text.trim() || !f.locator.value.trim()) throw Error('请填写来源文本和原文位置。')
      const size = Number(f.split_size.value),
        overlap = fixed ? Number(f.split_overlap.value) : 0
      if (!Number.isInteger(size) || size < 80 || size > 6000) throw Error('段长请填写 80 至 6000 的整数。')
      if (!Number.isInteger(overlap) || overlap < 0 || overlap > Math.min(500, size / 2))
        throw Error('重叠不能超过 500 或段长的一半。')
      const result = await api(base + '/split', {
        method,
        size,
        overlap,
        source_text,
        locator: f.locator.value,
        page_offsets: original ? doc.page_offsets || [] : [],
        first_page: doc.first || 1,
      })
      if (id !== serial || !draft.isConnected) return
      parts = result.parts.map((p, index) => ({ ...p, index, take: result.parts.length === 1 }))
      show()
    } catch (error) {
      if (id === serial) note.textContent = error.message
    }
  }
  f.split_method.onchange = split
  f.split_size.oninput = f.split_overlap.oninput = f.source_text.oninput = f.locator.oninput = invalidate
  $('[data-split-source]', draft).onclick = split
  filter.oninput = () => {
    page = 0
    show()
  }
  for (const btn of [all, none])
    btn.onclick = () => {
      for (const p of visible()) p.take = btn === all
      f.verified.checked = false
      show()
    }
  split()
  return () => {
    const hazard_codes = [...f.hazards.selectedOptions].map((o) => o.value)
    const clauses = parts
      .filter((p) => p.take)
      .map((p) => ({
        article: p.article.trim(),
        original_text: p.original_text,
        locator: p.locator,
        verify: f.verify.value.trim(),
        hazard_codes,
      }))
    if (!clauses.length) throw Error('请先切分并勾选要导入的片段。')
    if (clauses.some((c) => !c.article)) throw Error('请填写已选片段的条文号或检查项。')
    return clauses
  }
}
