import { $, api, btn, busy, can, date, dialog, empty, esc, go, icon, loading, opt, path, projectLabels, projectName, table } from './base.js'

import { modelName } from './models.js'
const labels = { image: '本地图片', video: '录像回放', camera: '摄像头抓拍' }
const deviceLabel = d => d.equipment_position || d.equipment_id
const action = (key, text, symbol = '', cls = '') =>
  `<button type="button" class="${cls}" data-cmd="${key}" title="${text}" aria-label="${text}">${symbol ? icon(symbol, 17) : ''}<span>${text}</span></button>`
const field = (name, label, options) => `<label>${label}<select name="${name}">${options}</select></label>`
const unique = arr => [...new Set(arr)]
const pointParams = (d, source = 0) => ({ project_id: d.project_id, equipment_id: d.equipment_id, source })
const region = d => [d.city || '未登记市', d.district || '未登记区县'].join(' · ')

function saveFrame(el, point, label) {
  const canvas = document.createElement('canvas')
  canvas.width = el.videoWidth || el.naturalWidth
  canvas.height = el.videoHeight || el.naturalHeight
  if (!canvas.width || !canvas.height) throw Error('请等待画面加载完成后再保存。')
  canvas.getContext('2d').drawImage(el, 0, 0)
  const stamp = new Date().toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const name = [projectName(point), deviceLabel(point), point.equipment_id, label, stamp].join('_')
  const a = document.createElement('a')
  a.download = name.replace(/[\\/:*?"<>|]/g, '-') + '.jpg'
  a.href = canvas.toDataURL('image/jpeg', .96)
  a.click()
}

async function records(box, point, detail, before) {
  const params = new URLSearchParams({ project_id: point.project_id })
  if (detail) params.set('equipment_id', point.equipment_id)
  if (before) params.set('before', before)
  const target = document.createElement('div')
  box.querySelector('[data-more]')?.remove()
  box.append(target)
  target.innerHTML = loading
  try {
    const {items, more} = await api('/monitor/history?' + params)
    if (!box.isConnected) return
    target.innerHTML = table(['巡检完成时间', '设备', '巡检结果', '查看'], items.map(r => [
      date(r.end_time) + (r.ai_model ? `<br><small>${esc(modelName(r.ai_model))}</small>` : ''), esc(r.equipment_id),
      r.status === 3 ? '<span class="red">巡检失败</span>' : r.quality_review_count ? `<span class="amber">画面质量待复核${r.hazard_count ? ` · ${r.hazard_count} 条隐患` : ''}</span>` : r.hazard_count ? `<span class="amber">发现 ${r.hazard_count} 条隐患</span>` : '未发现隐患',
      `<div class="row wrap"><a href="#${r.inspection_mode === 'network' ? 'network-task' : 'task'}/${path(r.task_id)}/${r.id}">画面与报告</a>${r.flow_id && can('flows') ? `<a href="#flow/${path(r.flow_id)}">整改流程</a>` : ''}</div>`,
    ]), detail ? '暂无可查看的设备巡检记录' : '暂无可查看的隐患或巡检失败记录')
    if (more) {
      target.insertAdjacentHTML('beforeend', '<button type="button" data-more>更早记录</button>')
      $('[data-more]', target).onclick = () => records(box, point, detail, items.at(-1).id)
    }
  } catch (err) {
    target.textContent = err.message
    target.insertAdjacentHTML('beforeend', '<button type="button">重试</button>')
    $('button', target).onclick = () => { target.remove(); records(box, point, detail, before) }
  }
}

export async function monitor({page, active, header, id}) {
  header('视频监控')
  const {devices, channel} = await api('/monitor/devices')
  if (!active()) return
  if (!devices.length) {
    page.innerHTML = `<section class="panel">${empty('暂无可查看的设备', '请确认项目已关联设备且当前账号已获授权。', '', 'cctv')}</section>`
    return
  }
  const projects = [...new Map(devices.map(d => [d.project_id, d])).values()]
  const projectOptions = projectLabels(projects)
  let [pid, target] = [projects[0].project_id, '']
  if (id) {
    try { [pid, target] = JSON.parse(id) } catch { pid = '' }
    if (!devices.some(d => d.project_id === pid && (!target || d.equipment_id === target))) {
      page.innerHTML = empty('设备不存在或未获授权', '', btn('back', '返回视频监控', '', 'primary', 'monitor'))
      return
    }
  }
  const phone = matchMedia('(max-width: 720px)')
  const compact = matchMedia('(max-width: 1060px)')
  let size = phone.matches || target ? 1 : 4, index = 0, timer, visible = [], filtered = [], options = projects
  const chosen = new Set(), sources = new Map()
  const source = d => sources.get(d) || 0
  const selected = d => d.sources[source(d)]
  const inspectable = d => can('inspect', d.project_id) && selected(d)?.enabled
  const release = new Map()
  const layout = [1, 4, 9, 16].map(n => opt(n, n === 1 ? '单画面' : n + ' 宫格', size === n)).join('')
  page.innerHTML = `<div class="vm">
    <details class="vm-filter panel" ${compact.matches ? '' : 'open'}>
      <summary>${icon('list-filter')}设备筛选</summary>
      <div class="vm-fields">
        ${field('city','市','')}${field('district','区县','')}
        <label class="vm-wide">搜索项目或设备<input type="search" name="search" placeholder="项目名称、设备或位置" maxlength="255"></label>
        <label class="vm-wide">项目
          <span class="vm-project">
            <span aria-hidden="true" class="vm-current"></span>${icon('chevron-down',16)}
            <select name="project" aria-label="选择项目"></select>
          </span>
        </label>
        ${field('kind','画面来源',opt('', '全部来源') + Object.entries(labels).map(([k,v])=>opt(k,v)).join(''))}
        ${field('status','登记状态',opt('','全部状态') + opt('online','在线 / 启用') + opt('offline','离线 / 停用') + opt('unknown','未登记 / 其他'))}
      </div>
      <div class="vm-list"></div>
    </details>
    <div class="vm-main">
      <div class="vm-heading"></div>
      <div class="vm-toolbar">
        <select name="layout" aria-label="画面布局">${layout}</select>
        <select name="interval" aria-label="轮巡间隔">${[10,30,60].map(n=>opt(n,n+' 秒',n===30)).join('')}</select>
        ${action('rotate','开始轮巡','rotate-cw')}
        ${action('wall','全屏','expand')}
        <div class="vm-pages">${action('prev','上一页','chevron-left','vm-icon')}<span></span>${action('next','下一页','chevron-right','vm-icon')}</div>
      </div>
      <div class="vm-grid"></div>
      <div class="vm-batch"></div>
      <section class="vm-events panel"><h2>项目隐患与巡检异常</h2><div></div></section>
    </div>
  </div>`
  const root = $('.vm', page), grid = $('.vm-grid',root)
  const control = name => $(`[name="${name}"]`,root)
  const button = name => $(`[data-cmd="${name}"]`, root)
  const status = d => ['1','在线','启用','正常'].includes(String(d.equipment_status)) ? 'online'
    : ['0','离线','异常','故障','停用','禁用'].includes(String(d.equipment_status)) ? 'offline' : 'unknown'
  const matches = d => (!control('city').value || (d.city || '未登记市') === control('city').value)
    && (!control('district').value || (d.district || '未登记区县') === control('district').value)
    && (!control('kind').value || d.sources.some(s=>s.kind === control('kind').value))
    && (!control('status').value || status(d) === control('status').value)
    && [projectName(d),d.equipment_id,d.equipment_position].some(v=>String(v || '').toLowerCase().includes(control('search').value.trim().toLowerCase()))
  const stop = () => {
    clearInterval(timer)
    timer = null
    $('span', button('rotate')).textContent = '开始轮巡'
    button('rotate').setAttribute('aria-label','开始轮巡')
    button('rotate').title = '开始轮巡'
  }
  function resetMedia() {
    for (const cleanup of release.values()) cleanup()
    release.clear()
  }
  async function load(tile, d) {
    release.get(tile)?.()
    const src = selected(d), box = $('.vm-frame',tile), save = $('[data-cmd=save]',tile)
    let url, media, stale = false
    save.disabled = true
    release.set(tile, () => {
      stale = true
      if (url) URL.revokeObjectURL(url)
      if (media?.tagName === 'VIDEO') { media.pause(); media.removeAttribute('src'); media.load() }
    })
    const fail = message => {
      if (stale) return
      save.disabled = true
      box.innerHTML = `<div>${icon('image-off',24)}<p>${esc(message)}</p>${src ? action('retry','重试','refresh-cw') : ''}</div>`
    }
    if (!src) return fail('未绑定可用画面')
    if (!src.enabled) return fail('设备已离线或停用，暂时无法查看画面。')
    box.innerHTML = '<span role="status">正在载入画面…</span>'
    const params = new URLSearchParams(pointParams(d, source(d)))
    const video = src.kind === 'video'
    media = document.createElement(video ? 'video' : 'img')
    media.onerror = () => fail(video ? '录像无法播放，请刷新授权或检查格式。' : '图片无法显示')
    media.addEventListener(video ? 'loadeddata' : 'load', () => { if (!stale) save.disabled = false })
    if (video) {
      media.controls = true
      media.muted = true
      media.playsInline = true
      media.preload = 'metadata'
      media.loop = true
      media.src = '/monitor/play/' + channel + '?' + params
      media.setAttribute('aria-label',deviceLabel(d) + '录像回放')
    } else {
      try {
        const blob = await api('/monitor/image?' + params)
        if (stale || !active()) return
        url = URL.createObjectURL(blob)
        media.alt = deviceLabel(d)
        media.src = url
        if (src.kind === 'camera') $('.vm-kind', tile).textContent = '抓拍 · ' + new Date().toLocaleTimeString('zh-CN',{hour12:false})
      } catch (err) { return fail(err.message) }
    }
    box.replaceChildren(media)
    if (video && size <= 4) media.play().catch(()=>{})
  }
  function batch() {
    $('.vm-batch',root).innerHTML = filtered.some(inspectable) ?
      `<label class="check"><input type="checkbox" name="all">全选本页可巡检设备</label>
       <span>已选 ${chosen.size} 台</span>${action('batch','批量巡检','scan-line','primary')}` : ''
    if (button('batch')) {
      button('batch').disabled = !chosen.size
      const eligible = visible.filter(inspectable)
      control('all').disabled = !eligible.length
      control('all').checked = eligible.length > 0 && eligible.every(d=>chosen.has(d))
      control('all').indeterminate = !control('all').checked && eligible.some(d=>chosen.has(d))
    }
  }
  function draw() {
    resetMedia()
    visible = filtered.slice(index*size,(index+1)*size)
    const pages = Math.ceil(filtered.length / size)
    $('.vm-pages > span',root).textContent = `${pages ? index+1 : 0} / ${pages}`
    button('prev').disabled = button('next').disabled = pages < 2
    button('rotate').disabled = pages < 2 && options.length < 2
    $('.vm-list',root).innerHTML = `<h3>项目点位 · ${filtered.length}</h3>${filtered.map((d,i)=>`
      <button type="button" data-point="${i}" aria-pressed="${visible.includes(d)}">
        ${icon('cctv',17)}
        <span class="vm-point-text">${esc(deviceLabel(d))}
          <small><span>${esc(d.equipment_id)}</span><span>${esc(labels[selected(d)?.kind] || '未接入')}</span></small>
        </span>
      </button>`).join('')}`
    grid.className = 'vm-grid vm-size-' + size
    grid.innerHTML = visible.map((d,i) => {
      const src = selected(d)
      return `<article class="vm-tile" data-slot="${i}">
        <div class="vm-name">${inspectable(d) ? `<input type="checkbox" name="pick" aria-label="选择${esc(deviceLabel(d))}" ${chosen.has(d)?'checked':''}>` : ''}
          <strong>${esc(deviceLabel(d))}</strong>${status(d)==='offline' ? '<span class="vm-offline">登记离线 / 停用</span>' : ''}<span class="vm-kind">${esc(labels[src?.kind] || '未接入')}</span>
        </div>
        <div class="vm-frame"></div>
        <div class="vm-controls">
          ${d.sources.length>1 ? `<select name="source" aria-label="切换画面来源">${d.sources.map((s,n)=>opt(n,labels[s.kind]+' '+(n+1),n===source(d))).join('')}</select>` : ''}
          ${action('zoom','放大画面','expand','vm-icon')}${action('save','保存当前画面','camera','vm-icon')}
          ${src?.kind==='camera' ? action('retry','重新抓拍','refresh-cw','vm-icon') : ''}
          ${can('tasks',pid) ? action('history','历史巡检','clock-3') : ''}
          ${inspectable(d) ? action('inspect','AI 巡检','scan-line') : ''}
        </div></article>`
    }).join('') || empty('没有匹配的设备','请调整筛选条件。')
    visible.forEach((d,i)=>load(grid.children[i],d))
    batch()
  }
  function refresh() {
    const matched = devices.filter(matches)
    const ids = new Set(matched.map(d=>d.project_id))
    options = projects.filter(p=>ids.has(p.project_id))
    if (!ids.has(pid)) pid = options[0]?.project_id
    control('project').innerHTML = options.map(p=>opt(p.project_id,projectOptions.get(p.project_id),pid===p.project_id)).join('') || opt('', '暂无匹配项目')
    $('.vm-current', root).textContent = control('project').selectedOptions[0].textContent
    filtered = matched.filter(d=>d.project_id===pid)
    if (control('kind').value) for (const d of filtered)
      sources.set(d,d.sources.findIndex(s=>s.kind===control('kind').value))
    const p = filtered[0]
    $('.vm-heading',root).innerHTML = p ? `<h2><a href="#project/${path(pid)}">${esc(projectName(p))}</a></h2><small>${esc(region(p))} · ${filtered.length} 个点位${options.length>1 ? ' · 轮巡范围为筛选后的 '+options.length+' 个项目' : ''}</small>` : ''
    index = target ? Math.max(0,filtered.findIndex(d=>d.equipment_id===target)) : 0
    target = ''
    chosen.clear()
    draw()
    const events = $('.vm-events',root)
    events.hidden = !p || !can('tasks', pid)
    const box = document.createElement('div')
    events.lastElementChild.replaceWith(box)
    if (!events.hidden) records(box,p,false)
  }
  function districts() {
    const city = control('city').value
    control('district').innerHTML = opt('','全部区县') + unique(projects.filter(p=>!city || (p.city || '未登记市')===city)
      .map(p=>p.district || '未登记区县')).map(v=>opt(v,v)).join('')
  }
  control('city').innerHTML = opt('','全部市') + unique(projects.map(p=>p.city || '未登记市')).map(v=>opt(v,v)).join('')
  districts()
  refresh()
  function advance() {
    if (document.hidden || document.querySelector('dialog[open]') || document.fullscreenElement?.closest('.vm-tile')) return
    if ((index+1)*size < filtered.length) { index++; draw() }
    else if (options.length > 1) {
      pid = options[(options.findIndex(p=>p.project_id===pid)+1)%options.length].project_id
      refresh()
    } else { index = 0; draw() }
  }
  function rotate() {
    if (timer) return stop()
    if (chosen.size) throw Error('请先完成巡检选择或取消勾选，再开始轮巡。')
    $('span',button('rotate')).textContent = '停止轮巡'
    button('rotate').setAttribute('aria-label','停止轮巡')
    button('rotate').title = '停止轮巡'
    timer = setInterval(advance,Number(control('interval').value)*1000)
  }
  function inspect(points) {
    const items = points.map(d=>pointParams(d,source(d)))
    dialog('新建巡检', `<h3>${esc(projectName(points[0]))}</h3>
      <ul>${points.map(d=>`<li>${esc(deviceLabel(d))} · ${labels[selected(d).kind]}</li>`).join('')}</ul>
      <p>共 ${items.length} 台设备。${points.some(d=>selected(d).kind==='video') ? '录像逐帧扫描，按秒和画面变化选取关键帧。同一目标的持续隐患合并为一条。' : ''}${points.some(d=>selected(d).kind==='camera') ? '摄像头在发起时重新抓拍。' : ''}创建后需确认发起，届时才会调用模型。</p>`,
      async () => {
        const task = await api('/monitor/inspections',{items})
        if (active()) go('task',task.task_id)
      },'创建任务')
  }
  let searchTimer
  const search = control('search')
  function filterDevices(e) {
    stop()
    clearTimeout(searchTimer)
    if (e.isComposing) return
    if (!search.value || e.key === 'Enter') return refresh()
    searchTimer = setTimeout(refresh,200)
  }
  search.oninput = filterDevices
  search.addEventListener('compositionend', filterDevices)
  search.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) filterDevices(e) }
  root.onchange = e => {
    const {name,value,checked} = e.target
    const d = visible[e.target.closest('[data-slot]')?.dataset.slot]
    if (name === 'interval') { if (timer) { stop(); rotate() }; return }
    stop()
    if (name === 'layout') {
      index = Math.floor(index*size/Number(value))
      size = Number(value)
      draw()
    } else if (name === 'source') {
      sources.set(d,Number(value))
      if (control('kind').value && selected(d).kind !== control('kind').value) {
        control('kind').value = ''
        refresh()
        return
      }
      chosen.delete(d)
      draw()
    } else if (name === 'all' || name === 'pick') {
      for (const point of name === 'all' ? visible.filter(inspectable) : [d]) {
        if (checked) chosen.add(point)
        else chosen.delete(point)
      }
      grid.querySelectorAll('[name=pick]').forEach(el=>{ el.checked=chosen.has(visible[el.closest('[data-slot]').dataset.slot]) })
      batch()
    } else if (['project','city','district','kind','status'].includes(name)) {
      clearTimeout(searchTimer)
      if (name === 'city') districts()
      if (name === 'project') pid = value
      refresh()
    }
  }
  async function expand(el) {
    if (document.fullscreenElement === el) return document.exitFullscreen()
    if (el.requestFullscreen) {
      try { await el.requestFullscreen(); return } catch {}
    }
    el.classList.toggle('vm-enlarged')
  }
  root.ondblclick = e => {
    const tile = e.target.closest('.vm-frame')?.closest('.vm-tile')
    if (tile && e.target.tagName !== 'VIDEO') { stop(); expand(tile) }
  }
  root.onclick = e => {
    const b = e.target.closest('button')
    if (!b) return
    const tile = b.closest('.vm-tile'), d = visible[tile?.dataset.slot], cmd = b.dataset.cmd
    busy(b, async () => {
      if (cmd === 'rotate') return rotate()
      stop()
      if (b.dataset.point !== undefined) {
        size = 1
        control('layout').value = '1'
        index = Number(b.dataset.point)
        if (compact.matches) $('.vm-filter',root).open = false
        draw()
      } else if (cmd === 'next' || cmd === 'prev') {
        const count = Math.ceil(filtered.length/size)
        index = (index + (cmd === 'next' ? 1 : -1) + count)%count
        draw()
      } else if (cmd === 'zoom' || cmd === 'wall') await expand(tile || root)
      else if (cmd === 'retry') await load(tile,d)
      else if (cmd === 'save') saveFrame($('img,video',tile),d,labels[selected(d).kind])
      else if (cmd === 'history') {
        const modal = dialog('历史巡检',`<h3>${esc(projectName(d))}</h3><p>${esc(deviceLabel(d))}</p><div class="vm-history"></div>`)
        records($('.vm-history',modal),d,true)
      } else if (cmd === 'inspect') inspect([d])
      else if (cmd === 'batch') inspect([...chosen])
    })
  }
  const escape = e => { if (e.key === 'Escape') $('.vm-enlarged',root)?.classList.remove('vm-enlarged') || root.classList.remove('vm-enlarged') }
  document.addEventListener('keydown',escape)
  const renew = setInterval(async () => {
    if (!active()) return
    try {
      const fresh = await api('/monitor/devices')
      if (active() && (fresh.channel !== channel || JSON.stringify(devices)!==JSON.stringify(fresh.devices))) go('monitor')
    } catch {
      if (active()) {
        stop()
        resetMedia()
        root.innerHTML = empty('无法确认画面权限','请重新加载设备。',btn('reload','重试'))
        clearInterval(renew)
      }
    }
  }, 60000)
  return () => {
    clearInterval(timer)
    clearInterval(renew)
    clearTimeout(searchTimer)
    document.removeEventListener('keydown',escape)
    resetMedia()
  }
}
