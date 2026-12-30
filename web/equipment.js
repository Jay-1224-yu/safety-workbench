import { $, actions, api, busy, dialog, esc, field, info, opt, path, projectName, reload, select } from './base.js'

const kinds = { camera: '摄像头', image: '本地图片', video: '本地视频' }
const hints = {
  camera: ['rtsp://主机地址:554/通道', '保存后隐藏地址。测试连接只抓取一张画面。'],
  image: ['例如：东门.jpg', '填写服务器 image 目录内的文件名或相对路径，支持 JPG、PNG 和 WebP。'],
  video: ['例如：东门.mp4', '填写服务器 video 目录内的文件名或相对路径，建议使用 MP4。'],
}
let result

function deviceForm(project, base, done, device) {
  const editing = Boolean(device)
  const original = device?.kind || 'camera'
  const options = Object.entries(kinds).map(([key, label]) => opt(key, label, original === key)).join('')
  const identity = editing ? info({ 项目: project, 设备编号: device.equipment_id || '未登记' }) : info({ 项目: project })
  const status = select('登记状态', 'equipment_status', ['启用', '停用', '离线'].map(s => opt(s, s)).join(''))
  const d = dialog(
    editing ? '编辑设备' : '添加设备',
    identity +
    (editing ? '' : field('设备编号', 'equipment_id', '', 'required maxlength="255" placeholder="项目内唯一，如 CAM-01"')) +
    field('安装位置', 'equipment_position', device?.equipment_position || '', 'required maxlength="255" placeholder="如 工地东门"') +
    `<div class="${editing ? '' : 'fields'}">${select('设备类型', 'kind',
      (original === 'legacy' ? opt('legacy', '保留原有绑定', true) : '') + options)}${editing ? '' : status}</div>
    <div class="sourceInput">
      <label><span class="sourceLabel"></span><input name="equipment_url" maxlength="255" autocomplete="off" spellcheck="false" aria-describedby="sourceHint"></label>
      <p class="muted" id="sourceHint"></p>
      <button class="testConnection" type="button">测试连接</button>
      <div class="devicePreview" role="status"></div>
    </div>`,
    async values => {
      const body = { equipment_position: values.equipment_position }
      if (editing) body.version = device.version
      else Object.assign(body, { equipment_id: values.equipment_id, equipment_status: values.equipment_status })
      const source = values.equipment_url.trim()
      if (values.kind !== 'legacy' && !(editing && original === values.kind &&
          (original === 'camera' ? !source : source === device.equipment_url))) {
        Object.assign(body, { kind: values.kind, equipment_url: source })
      }
      await api(editing ? base + '/' + device.id : base, body, editing ? 'PUT' : 'POST')
      done(editing ? '已更新设备 ' + device.equipment_id : '已添加设备 ' + values.equipment_id.trim())
    }, editing ? '保存修改' : '添加设备', 'deviceDialog',
  )
  const kind = $('[name=kind]', d), input = $('[name=equipment_url]', d)
  const test = $('.testConnection', d), preview = $('.devicePreview', d)
  let revision = 0, picture
  function clearPreview() {
    revision++
    if (picture) URL.revokeObjectURL(picture)
    picture = null
    preview.replaceChildren()
  }
  function changeSource() {
    clearPreview()
    const type = kind.value
    const keep = editing && type === original
    const savedCamera = keep && type === 'camera'
    $('.sourceInput', d).hidden = type === 'legacy'
    input.value = keep && ['image', 'video'].includes(type) ? device.equipment_url : ''
    input.required = !savedCamera && type !== 'legacy'
    test.hidden = type !== 'camera'
    if (type === 'legacy') return
    $('.sourceLabel', d).textContent = type === 'camera' ? 'RTSP 地址' : '媒体路径'
    input.placeholder = savedCamera ? '留空保留已绑定的摄像头' : hints[type][0]
    $('#sourceHint', d).textContent = savedCamera ? '如需更换摄像头，请填写新地址。留空可测试原摄像头。' : hints[type][1]
  }
  input.oninput = clearPreview
  kind.onchange = changeSource
  changeSource()
  d.addEventListener('close', clearPreview, { once: true })
  test.onclick = () => busy(test, async () => {
    if (!input.reportValidity()) return
    clearPreview()
    const request = revision
    const address = input.value.trim()
    if (!address && (!editing || original !== 'camera')) {
      preview.innerHTML = '<span class="red">请填写 RTSP 摄像头地址。</span>'
      return
    }
    preview.textContent = '正在连接摄像头并抓拍…'
    try {
      const blob = await api(base + '/test', address ? { equipment_url: address }
        : { record_id: device.id, version: device.version })
      if (request !== revision || !d.open) return
      const img = new Image()
      picture = URL.createObjectURL(blob)
      img.alt = '摄像头测试抓拍'
      img.src = picture
      await img.decode()
      if (request !== revision || !d.open) return
      preview.innerHTML = '<span class="green">连接成功，请核对画面。</span>'
      preview.append(img)
      preview.scrollIntoView({ block: 'nearest' })
    } catch (error) {
      if (request !== revision || !d.open) return
      preview.innerHTML = `<span class="red">${esc(error.name === 'EncodingError' ? '画面无法显示，请重新测试。' : error.message)}</span>`
      preview.scrollIntoView({ block: 'nearest' })
    }
  })
}

function importForm(project, base, done) {
  const d = dialog('批量导入设备',
    info({ 项目: project }) +
    `<p>请按模板填写设备编号、安装位置、设备类型和地址。状态留空默认启用。</p>
    <button type="button" class="downloadSheet">下载 Excel 模板</button>
    <label>选择 Excel 文件<input type="file" required name="file" accept=".xlsx"></label>
    <p class="muted">每次最多 200 行、1 MB。编号重复或内容有误时，整批不会导入。</p>`,
    async (_, form) => {
      const data = await api(base + '/import', form)
      done(`已导入 ${data.imported} 台设备`)
    }, '确认导入', 'deviceDialog')
  const download = $('.downloadSheet', d)
  $('[name=file]', d).onchange = () => $('.notice', d)?.remove()
  download.onclick = () => busy(download, async () => {
    const file = await api(base + '/template')
    if (!d.open) return
    const link = document.createElement('a')
    link.href = URL.createObjectURL(file)
    link.download = '设备导入模板.xlsx'
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  })
}

export function bindEquipment(project, devices, page, active) {
  const name = projectName(project)
  const base = '/projects/' + path(project.project_id) + '/equipment'
  if (result?.base === base) {
    const box = $('.deviceResult', page)
    box.textContent = result.text
    $('.equipmentSection', page).scrollIntoView({ block: 'nearest' })
  }
  result = null
  const done = text => {
    if (!active()) return
    result = { base, text }
    reload()
  }
  const record = id => devices.find(d => String(d.id) === id)
  function confirm(device, remove) {
    const action = remove ? '删除' : device.active ? '停用' : '启用'
    const multiple = devices.filter(d => d.equipment_id === device.equipment_id).length > 1
    const what = multiple ? '这条媒体绑定' : '设备'
    const consequence = remove ? '仅移除当前项目中的绑定，保留源文件和历史巡检记录。'
      : device.active ? '停用后将停止预览和后续巡检。' : '启用后可查看画面并参与巡检。'
    dialog(action + what, info({ 项目: name, 设备编号: device.equipment_id || '未登记',
      安装位置: device.equipment_position, 绑定媒体: device.equipment_url }) + `<p>${consequence}</p>`,
    async () => {
      const body = { version: device.version }
      if (!remove) body.enabled = !device.active
      await api(base + '/' + device.id, body, remove ? 'DELETE' : 'PATCH')
      done('已' + action + what + ' ' + (device.equipment_id || ''))
    }, '确认' + action, 'deviceDialog', remove ? 'danger' : 'primary')
  }
  const handlers = {
    deviceAdd: () => deviceForm(name, base, done),
    deviceEdit: id => deviceForm(name, base, done, record(id)),
    deviceImport: () => importForm(name, base, done),
    deviceToggle: id => confirm(record(id), false),
    deviceDelete: id => confirm(record(id), true),
  }
  Object.assign(actions, handlers)
  return () => {
    for (const key of Object.keys(handlers)) delete actions[key]
  }
}
