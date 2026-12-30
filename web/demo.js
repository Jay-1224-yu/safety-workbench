import { $, api, esc, icon } from '/web/base.js'

const home = document.body.classList.contains('account-page')
const links = [
  ['vision', '识别报告', 'scan-line'],
  ['knowledge', '规范知识库', 'folder-open'],
  ['digital', '数字员工', 'user-round'],
]
const arrow = icon('chevron-right', 18)

function role(entry, label, name) {
  return `<button type="button" data-entry="${entry}">${icon(name, 17)}${label}</button>`
}

function showPreview() {
  const photo = $('#evidence-sample')
  const box = $('.sample-box')
  const caption = $('#sample-caption')
  let current = 'before'
  function setView(mode) {
    const after = mode === 'after'
    const key = after ? 'after' : 'before'
    if (current !== key) {
      current = key
      photo.src = '/demo/sample/' + key
    }
    box.hidden = mode !== 'marked'
    photo.alt = after ? '整改对照样例，原空缺处有连续护栏' : '晴川科创中心五层，两段黄色护栏之间存在缺口'
    caption.textContent = after ? '同一位置补齐护栏的合成对照图' : mode === 'marked' ? '红框标出演示隐患位置' : '巡检原图，未添加标注'
    document.querySelectorAll('[data-photo]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.photo === mode))
    })
  }
  for (const button of document.querySelectorAll('[data-photo]')) {
    button.addEventListener('click', () => setView(button.dataset.photo))
  }
  photo.onerror = () => { box.hidden = true; caption.textContent = '图片未加载，请刷新页面。' }
}

function showcase(data) {
  return `<div class="walk-title">
    <div><h1>AI 现场巡检</h1>
      <p>${esc(data.project)}<span> · </span>五层南侧临边</p>
    </div>
    <div class="sample-switch" role="group" aria-label="对照现场画面">
      <button data-photo="original" aria-pressed="false">原图</button>
      <button data-photo="marked" aria-pressed="true">识别标注</button>
      <button data-photo="after" aria-pressed="false">整改对照</button>
    </div>
  </div>
  <section class="walk-evidence" aria-label="现场识别样例">
    <figure>
      <img id="evidence-sample" src="/demo/sample/before" width="1536" height="1024" alt="五层南侧楼板的两段黄色护栏之间存在缺口">
      <div class="sample-box" aria-hidden="true"><span>临边缺口</span></div>
      <figcaption id="sample-caption" aria-live="polite">红框标出演示隐患位置</figcaption>
    </figure>
    <div class="walk-finding">
      <div class="sample-status">${icon('circle-alert', 18)}高风险 · 待人工复核</div>
      <h2>楼层临边防护中断</h2>
      <p>两侧黄色立柱之间留有缺口，横杆和踢脚板在这里中断。现场人员靠近时可能坠落。</p>
      <div class="walk-citation">
        <h3>${icon('folder-open', 17)}${esc(data.clause.title)} · ${esc(data.clause.article)}</h3>
        <blockquote>${esc(data.clause.original_text)}</blockquote>
      </div>
      <button class="primary" type="button" data-entry="vision">查看识别报告 ${arrow}</button>
    </div>
  </section>
  <nav class="walk-next" aria-label="继续体验">
    <button type="button" data-entry="knowledge">
      ${icon('folder-open', 26)}<span><strong>规范知识库</strong><small>查阅巡检清单，核对条款和适用项目</small></span>${arrow}
    </button>
    <button type="button" data-entry="digital">
      ${icon('user-round', 26)}<span><strong>数字员工</strong><small>问问“${esc(data.project)}的临边防护有哪些要求？”</small></span>${arrow}
    </button>
  </nav>
  <div class="walk-roles">
    <details><summary>${icon('chevron-right', 17)}切换角色体验整改</summary>
      <p>用总监理工程师交接隐患，再由现场安全员提交说明和照片。再由总监理工程师退回补证或确认销项。</p>
      <div class="role-actions">
        ${role('lead', '总监理工程师', 'list-checks')}
        ${role('safety', '现场安全员', 'square-check-big')}
        ${role('manager', '项目经理看进度', 'clipboard-check')}
        ${role('review', '监理审核', 'shield-check')}
        <a href="/demo/sample/after" download="整改对照.png">下载临边整改图</a>
        <a href="/demo/sample/cover" download="洞口整改.png">下载洞口整改图</a>
      </div>
    </details>
    <button type="button" data-entry="overview">查看监管总览 ${arrow}</button>
  </div>`
}

async function renderHome() {
  document.title = 'AI 现场巡检 · 安全监管演示'
  document.body.className = 'demo-home'
  const header = $('.account-header')
  header.className = 'walk-header'
  $('.account-back').remove()
  header.insertAdjacentHTML('beforeend',
    `<span class="walk-note">${icon('shield-check', 18)}本地演示<span>合成图像 · 模型结果为预设</span></span>`)
  const main = $('main')
  main.className = 'walk-main'
  main.innerHTML = '<p role="status">正在读取演示批次…</p>'
  try {
    const data = await api('/demo/catalog', undefined, 'GET', null)
    main.innerHTML = showcase(data)
    showPreview()
  } catch (err) {
    main.innerHTML = `<p role="alert">${esc(err.message)}</p><a href="/">重新加载</a>`
  }
}

function toolbar() {
  const bar = document.createElement('nav')
  bar.className = 'walk-toolbar'
  bar.setAttribute('aria-label', '演示导航')
  bar.innerHTML = `<a href="/">${icon('chevron-left', 17)}演示首页</a>
    <span>本地演示 · 模型结果为预设</span>
    <div>${links.map(args => role(...args)).join('')}</div>`
  $('#content').prepend(bar)
}

let switching = false
document.addEventListener('click', async event => {
  const button = event.target.closest('[data-entry]')
  if (!button || switching) return
  switching = true
  $('.walk-error')?.remove()
  button.setAttribute('aria-busy', 'true')
  button.disabled = true
  try {
    const response = await fetch('/demo/session', {
      method: 'POST', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-Safety-Demo': 'local' },
      body: JSON.stringify({ entry: button.dataset.entry }),
    })
    const data = await response.json()
    if (!response.ok) throw Error(data.detail ?? '无法进入示例，请刷新重试。')
    sessionStorage.setItem('auth', data.access_token)
    // Force a new document even when switching tabs within /workbench. Never keep the last role's view.
    if (home) location.assign('/workbench#' + data.destination)
    else {
      history.replaceState(null, '', '/workbench#' + data.destination)
      location.reload()
    }
  } catch (err) {
    const alert = document.createElement('p')
    alert.className = 'walk-error red'
    alert.setAttribute('role', 'alert')
    alert.textContent = err.message
    button.after(alert)
    button.disabled = false
    button.removeAttribute('aria-busy')
    switching = false
  }
})
window.addEventListener('pageshow', e => {
  if (e.persisted && home) location.reload()
})
if (home) renderHome()
else toolbar()
