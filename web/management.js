import {
  $,
  actions,
  admin,
  api,
  btn,
  busy,
  can,
  check,
  creditInput,
  date,
  dialog,
  empty,
  esc,
  field,
  go,
  info,
  icon,
  loading,
  message,
  levels,
  opt,
  orgTypes,
  path,
  phoneInput,
  projectName,
  projectLabels,
  staffingNotice,
  monitorLink,
  reload,
  roleUnits,
  roles,
  select,
  state,
  submit,
  table,
} from './base.js'

const panel = (content) => '<section class="panel">' + content + '</section>'
const enabled = (v) => (v ? '已启用' : '已停用')
const optional = (label, name, v, type = 'text') => field(label, name, v, '', type)
const positive = (label, name, v, req = 'required') =>
  field(label, name, v, req + ' min="1" max="10000"', 'number')
const projectPath = (id) => '/projects/' + path(id)
const pendingPeople = '待三方配置人员'
const partyTypes = { owner: '建设单位', contractor: '施工企业', supervisor: '监理单位' }
const permitProjectFields = [
  'construction_permit', 'project_id', 'project_name', 'city', 'district', 'project_address',
  'project_type', 'process_status', 'start_date', 'end_date',
]
const partyLabel = (type) => (type === '施工企业' ? '施工单位' : type)
const projectStatus = (status) =>
  status === pendingPeople ? `<span class="status staffingStatus">${icon('users', 15)}${status}</span>` : esc(status)
const editButton = (act, value = '') => (admin() ? btn(act, '编辑', 'pencil', 'link', value) : '')
let projectsData = [],
  members = [],
  projectParties = [],
  rules = [],
  users = [],
  orgs = []
const regionExpansion = new Map()

function regionSummary(name, counts) {
  return `<summary>${icon('chevron-right', 18)}<strong>${esc(name)}</strong><span class="regionCount">${counts}</span></summary>`
}

function projectHierarchy(data) {
  if (!data.length) return empty('暂无项目')
  const cities = new Map()
  for (const project of data) {
    const city = project.city || '未登记市'
    const district = project.district || '未登记区'
    if (!cities.has(city)) cities.set(city, new Map())
    const districts = cities.get(city)
    if (!districts.has(district)) districts.set(district, [])
    districts.get(district).push(project)
  }
  const sorted = (groups) => [...groups].sort(([a], [b]) => a.localeCompare(b, 'zh-CN'))
  const opened = (key) => regionExpansion.get(key) !== false ? 'open' : ''
  const districtsCount = [...cities.values()].reduce((total, districts) => total + districts.size, 0)
  return `<div class="regionToolbar split wrap"><p class="muted">${cities.size} 个市 · ${districtsCount} 个区 · ${data.length} 个项目</p><div class="row">${btn('regionsExpand', '全部展开', '', 'link', 'open')}${btn('regionsExpand', '全部收起', '', 'link', 'closed')}</div></div>
    <div class="projectRegions" aria-label="市、区、项目三级目录">${sorted(cities).map(([city, districts]) => {
      const cityKey = JSON.stringify([city])
      const total = [...districts.values()].reduce((n, projects) => n + projects.length, 0)
      return `<details class="regionCity" data-region="${esc(cityKey)}" ${opened(cityKey)}>
        ${regionSummary(city, `${districts.size} 个区 · ${total} 个项目`)}
        <div class="regionDistricts">${sorted(districts).map(([district, projects]) => {
          const districtKey = JSON.stringify([city, district])
          return `<details class="regionDistrict" data-region="${esc(districtKey)}" ${opened(districtKey)}>
            ${regionSummary(district, `${projects.length} 个项目`)}
            <div class="regionProjects">${table(
              ['项目名称', '编号', '状态', '有效设备', '随机抽检', '操作'],
              projects.map((p) => [
                `<a class="projectLink" href="#project/${path(p.project_id)}">${esc(projectName(p))}</a>`,
                esc(p.project_id), projectStatus(p.project_status), p.device_count + ' 台',
                enabled(p.inspection_enabled), `<a class="link" href="#project/${path(p.project_id)}">查看项目</a>`,
              ]),
            )}</div></details>`
        }).join('')}</div></details>`
    }).join('')}</div>`
}

actions.regionsExpand = (value) => {
  document.querySelectorAll('.projectRegions details[data-region]').forEach((group) => {
    group.open = value === 'open'
    regionExpansion.set(group.dataset.region, group.open)
  })
}

export async function projects({ page, active, header }) {
  header('项目与设备', can('create_project') ? btn('projectCreate', '新建项目', 'plus', 'primary') : '')
  const data = await api('/projects')
  if (!active()) return
  projectsData = data
  page.innerHTML = panel(projectHierarchy(data))
  page.querySelectorAll('.projectRegions details[data-region]').forEach((group) => {
    group.addEventListener('toggle', () => regionExpansion.set(group.dataset.region, group.open))
  })
}
actions.projectCreate = () => go('project-create')

function projectPhoneCodes(form) {
  const url = '/projects/phone-verification'
  const tip = $('#verificationHint', form)
  const keys = Object.keys(partyTypes)
  const fields = form.elements
  const pending = new Map()
  const cooldown = new Map()
  let policy, disposed = false, timer, loadingPolicy = false
  const buttons = Object.fromEntries(keys.map(k => [k, $(`[data-code-for="${k}"]`, form)]))
  const status = k => $('#' + k + '_status', form)
  const phone = k => fields[k + '_phone'].value.trim()
  const code = k => fields[k + '_code']
  const canCheck = k => policy?.provider === 'pnvs' && pending.get(k)?.id && /^[0-9]{6}$/.test(code(k).value)
  function dataFor(k) {
    return {
      role: k, phone: phone(k), project_id: fields.project_id.value.trim(),
      project_name: fields.project_name.value.trim(), construction_permit: fields.construction_permit.value.trim(),
      name: fields[k + '_name'].value.trim(), credit_code: fields[k + '_credit_code'].value.trim(),
    }
  }
  function reset(k) {
    pending.delete(k)
    code(k).value = ''
    code(k).removeAttribute('aria-invalid')
    status(k).textContent = ''
  }
  function update() {
    clearTimeout(timer)
    if (disposed) return
    const now = Date.now()
    let ticking = false
    for (const k of keys) {
      let request = pending.get(k)
      if (request?.expires <= now) {
        reset(k)
        request = null
        status(k).textContent = '验证码已过期，请重新获取。'
        status(k).className = 'red'
      }
      const seconds = Math.ceil(((cooldown.get(phone(k)) || 0) - now) / 1000)
      const waiting = seconds > 0
      const sending = request?.sending
      const checking = request?.checking
      const verified = request?.verified
      const needsCode = Boolean(policy?.required && phone(k))
      const input = code(k)
      input.required = needsCode
      input.disabled = !needsCode || !policy?.ready || Boolean(sending)
      input.readOnly = Boolean(checking || verified)
      const ready = Boolean(policy?.ready)
      const unavailable = loadingPolicy ? '检查中…' : !policy ? '重新检查' : '检查状态'
      input.placeholder = ready ? '6 位数字' : loadingPolicy ? '正在检查' :
        !policy ? '读取失败' : policy.required ? '暂不可用' : '验证未开启'
      buttons[k].disabled = loadingPolicy || sending || checking || verified ||
        (ready && (!MOBILE_NUMBER.test(phone(k)) || (!canCheck(k) && waiting)))
      const label = !ready ? unavailable : verified ? '已通过' : checking ? '核验中…' :
        canCheck(k) ? '核验验证码' : sending ? '发送中…' : waiting ? seconds + ' 秒后重发' :
          request?.id ? '重新获取' : '获取验证码'
      buttons[k].textContent = label
      buttons[k].setAttribute('aria-label', partyLabel(partyTypes[k]) + '负责人 · ' + label)
      buttons[k].setAttribute('aria-describedby', ready ? k + '_status' : 'verificationHint')
      if (waiting || pending.get(k)?.expires) ticking = true
    }
    if (ticking) timer = setTimeout(update, 1000)
  }
  async function loadPolicy(checkedKey) {
    if (loadingPolicy || disposed) return
    loadingPolicy = true
    tip.textContent = '正在读取手机号验证设置…'
    update()
    try {
      const next = await api(url)
      if (disposed) return
      if (typeof next?.ready !== 'boolean' || typeof next?.required !== 'boolean') throw Error()
      policy = next
      $('#projectNoticeHint', form).hidden = policy.provider === 'pnvs'
      if (policy.ready) tip.textContent = '填写手机号后，请分别获取并输入 6 位验证码。5 分钟内有效，发送短信可能计费。' +
        (policy.provider === 'pnvs' ? '可逐个核验，也可在创建项目时一起核验。' : '')
      else {
        const reason = policy.required ? '手机号验证暂不可用。' : '建档手机号验证未开启。'
        tip.textContent = reason + '请联系平台管理员开启，再点击「检查状态」。'
      }
    } catch {
      if (disposed) return
      policy = null
      tip.innerHTML = '暂时无法读取验证设置。<button type="button" class="link">重试</button>'
      $('button', tip).onclick = () => loadPolicy()
    }
    loadingPolicy = false
    for (const k of keys) {
      if (!pending.has(k)) status(k).textContent = ''
    }
    if (checkedKey && !pending.has(checkedKey)) {
      status(checkedKey).className = policy?.ready ? 'green' : 'muted'
      status(checkedKey).textContent = policy?.ready ?
        '验证已开启。请点击「获取验证码」发送短信。' : !policy ? '检查失败，请重试。' :
          '仍无法发送验证码，请联系平台管理员检查短信设置。'
    }
    update()
  }
  function refreshWhenVisible() {
    if (!document.hidden && !policy?.ready && form.isConnected) loadPolicy()
  }
  window.addEventListener('focus', refreshWhenVisible)
  document.addEventListener('visibilitychange', refreshWhenVisible)
  const MOBILE_NUMBER = /^1[3-9][0-9]{9}$/
  for (const k of keys) {
    const unit = partyLabel(partyTypes[k])
    const relevant = ['project_id', 'construction_permit', k + '_name', k + '_credit_code', k + '_phone']
    for (const name of relevant) fields[name].addEventListener('input', () => { reset(k); update() })
    code(k).oninput = () => {
      if (code(k).hasAttribute('aria-invalid')) {
        code(k).removeAttribute('aria-invalid')
        status(k).textContent = ''
      }
      update()
    }
    buttons[k].onclick = async () => {
      if (buttons[k].disabled) return
      // 重新检查和配置只更新状态。用户明确点击「获取验证码」后才提交计费请求。
      if (!policy?.ready) {
        await loadPolicy(k)
        return
      }
      for (const name of [...relevant, 'project_name']) if (!fields[name].reportValidity()) return
      if (!policy?.ready || !phone(k) || buttons[k].disabled) return
      if (canCheck(k)) {
        const request = pending.get(k)
        request.checking = true
        update()
        try {
          const result = await api(url + '/check', {
            ...dataFor(k), verification_id: request.id, verification_code: code(k).value.trim(),
          })
          if (disposed || pending.get(k) !== request) return
          if (!result.verified) throw Error('验证码未通过，请重新输入。')
          request.verified = true
          code(k).removeAttribute('aria-invalid')
          status(k).className = 'green'
          status(k).textContent = unit + '负责人手机号已通过核验，请在有效期内完成建档。'
        } catch (error) {
          if (disposed || pending.get(k) !== request) return
          status(k).className = 'red'
          status(k).textContent = error.message
          code(k).setAttribute('aria-invalid', 'true')
        } finally {
          request.checking = false
          update()
        }
        return
      }
      if (policy.provider === 'pnvs' && keys.some(other => other !== k && phone(other) === phone(k) &&
        pending.has(other) && !pending.get(other).verified)) {
        status(k).className = 'red'
        status(k).textContent = '同一手机号已在另一单位申请验证码，请先完成该单位的核验。'
        return
      }
      reset(k)
      const request = { sending: true, phone: phone(k) }
      pending.set(k, request)
      status(k).className = 'muted'
      status(k).textContent = '正在提交' + unit + '的短信请求…'
      update()
      try {
        const result = await api(url, dataFor(k))
        cooldown.set(request.phone, Date.now() + result.retry_after * 1000)
        if (disposed || pending.get(k) !== request) return
        request.id = result.verification_id
        request.expires = Date.now() + result.expires_in * 1000
        status(k).textContent = result.state === 'unknown' ?
          '发送结果待核对。若已收到验证码，可直接填写。' : `已向 ${result.phone_mask} 提交发送请求，请查收。`
      } catch (error) {
        if (disposed || pending.get(k) !== request) return
        pending.delete(k)
        if (error.message.includes('验证码未配置')) await loadPolicy()
        if (disposed || pending.has(k)) return
        status(k).textContent = error.message
        status(k).className = 'red'
      } finally {
        request.sending = false
        update()
      }
    }
  }
  loadPolicy()
  update()
  return {
    reset() { keys.forEach(reset); update() },
    showError(text) {
      const key = keys.find(k => text.includes(partyLabel(partyTypes[k])) && text.includes('验证码'))
      if (!key || !form.isConnected) return false
      const target = code(key)
      if (pending.has(key)) pending.get(key).verified = false
      update()
      target.setAttribute('aria-invalid', 'true')
      status(key).textContent = text
      status(key).className = 'red'
      target.focus({ preventScroll: true })
      target.select()
      target.scrollIntoView({ block: 'center' })
      return true
    },
    append(k, party) {
      if (!party.phone) return
      if (!policy) throw Error('请先重试读取手机号验证设置。')
      if (!policy.required) return
      if (!policy.ready) throw Error('验证码配置异常，请联系平台管理员。')
      const request = pending.get(k)
      if (request?.checking) throw Error('正在核验验证码，请稍后提交。')
      if (!request?.id || request.phone !== party.phone || request.expires <= Date.now()) {
        throw Error(`请先获取${partyLabel(partyTypes[k])}负责人的手机验证码。`)
      }
      party.verification_id = request.id
      party.verification_code = code(k).value.trim()
    },
    dispose() {
      disposed = true
      clearTimeout(timer)
      pending.clear()
      window.removeEventListener('focus', refreshWhenVisible)
      document.removeEventListener('visibilitychange', refreshWhenVisible)
    },
  }
}

export function projectCreate({ page, header }) {
  header('新建项目')
  const u = state.user
  page.innerHTML = `<form class="panel padded permitForm">
    <section aria-labelledby="permit-heading">
      <h2 id="permit-heading">施工许可证</h2>
      ${field('许可证原件', 'permit', '', 'required accept=".pdf,.jpg,.jpeg,.png" aria-describedby="permit-hint"', 'file')}
      <p id="permit-hint" class="help" role="status">上传 PDF、JPG 或 PNG（最大 10 MB），系统会识别并预填可读字段。</p>
      <a class="link" id="permit-preview" target="_blank" rel="noopener" hidden>预览施工许可证（新窗口）</a>
    </section>
    <fieldset class="permitSection" hidden disabled>
      <legend>项目档案</legend>
      <p class="help">请对照许可证核对预填内容，并补齐空白的必填项。许可证编号用于查重。</p>
      <div class="fields">
        ${field('施工许可证编号', 'construction_permit', '', 'required maxlength="255"')}
        ${field('项目编号', 'project_id', '', 'required maxlength="255"')}
        ${field('项目名称', 'project_name', '', 'required maxlength="255"')}
        ${field('市', 'city', '', 'required maxlength="100" placeholder="例如：明州市"')}
        ${field('区', 'district', '', 'required maxlength="100" placeholder="例如：海棠区"')}
        ${field('项目地址', 'project_address', '', 'required maxlength="500"')}
        ${field('工程类型（选填）', 'project_type', '', 'maxlength="100"')}
        ${optional('施工阶段（选填）', 'process_status')}
        ${optional('开工日期（选填）', 'start_date', '', 'date')}
        ${optional('计划竣工日期（选填）', 'end_date', '', 'date')}
      </div>
    </fieldset>
    <fieldset class="permitSection" hidden disabled>
      <legend>参建单位</legend>
      <p class="help">新主账号以单位名称登录。请联系管理员核验身份并领取一次性激活码。已有账号保留原联系方式。</p>
      <p class="help" id="projectNoticeHint" hidden>启用短信后，项目创建成功时将通知三方主账号，未登记有效手机号的账号会跳过。</p>
      <p class="help" id="verificationHint" role="status">正在读取手机号验证设置…</p>
      ${Object.entries(partyTypes).map(([key, unit]) => {
        const own = u.role_type === unit
        return `<fieldset class="partyFields"><legend>${partyLabel(unit)}</legend><div class="fields">
          ${field('单位名称', key + '_name', own ? u.org_name : '', 'required maxlength="255"' + (own ? ' readonly' : ''))}
          ${creditInput(key + '_credit_code', own ? u.credit_code : '', own && Boolean(u.credit_code))}
          ${field('负责人手机号（选填）', key + '_phone', '', 'inputmode="tel" autocomplete="off" pattern="1[3-9][0-9]{9}" maxlength="11" placeholder="11 位手机号码"', 'tel')}
          <div class="partyCode"><label for="${key}_code">短信验证码</label>
            <div class="row"><input id="${key}_code" name="${key}_code" inputmode="numeric" autocomplete="one-time-code"
              pattern="[0-9]{6}" maxlength="6" placeholder="6 位数字" aria-describedby="${key}_status" disabled>
              <button type="button" data-code-for="${key}" aria-label="获取${partyLabel(unit)}负责人验证码" disabled>获取验证码</button></div>
          </div>
        </div><small role="status" id="${key}_status" class="muted"></small></fieldset>`
      }).join('')}
    </fieldset>
    <div class="row permitActions">
      <a class="link" href="#projects">取消</a>
      ${submit('创建项目', 'primary createPermit')}
    </div>
  </form>`
  const form = $('form', page)
  const verification = projectPhoneCodes(form)
  const input = form.elements.permit
  const hint = $('#permit-hint', form)
  const preview = $('#permit-preview', form)
  const createButton = $('.createPermit', form)
  createButton.hidden = true
  let previewUrl
  let revision = 0
  let recognizing = false
  const autofilled = new Map()
  const edited = new Set()
  form.addEventListener('input', (event) => {
    if (event.target !== input) edited.add(event.target)
  })
  input.onchange = async () => {
    verification.reset()
    const requestRevision = ++revision
    if (previewUrl) URL.revokeObjectURL(previewUrl)
    previewUrl = undefined
    for (const [control, oldValue] of autofilled) {
      if (!edited.has(control) && control.value === oldValue) control.value = ''
    }
    autofilled.clear()
    const [file] = input.files
    let error = ''
    if (file && !/\.(pdf|jpe?g|png)$/i.test(file.name)) error = '请选择 PDF、JPG 或 PNG 格式的许可证。'
    if (file?.size > 10 * 1024 * 1024) error = '文件超过 10 MB，请更换施工许可证文件。'
    if (file && file.size === 0) error = '文件为空，请重新选择。'
    const ready = Boolean(file && !error)
    input.setCustomValidity(error)
    input.setAttribute('aria-invalid', String(Boolean(error)))
    hint.textContent = error || (ready ? '正在识别施工许可证…' : '上传 PDF、JPG 或 PNG（最大 10 MB），系统会识别并预填可读字段。')
    hint.classList.toggle('red', Boolean(error))
    preview.hidden = !ready
    if (ready) {
      previewUrl = URL.createObjectURL(file)
      preview.href = previewUrl
    }
    form.querySelectorAll('.permitSection').forEach((group) => {
      group.hidden = group.disabled = !ready
    })
    createButton.hidden = !ready
    recognizing = createButton.disabled = ready
    if (!ready) return
    const upload = new FormData()
    upload.append('permit', file)
    try {
      const { fields } = await api('/projects/permit-preview', upload)
      if (requestRevision !== revision || !form.isConnected) return
      let differentUnit = false
      const prefill = (name, value) => {
        if (!value) return
        const control = form.elements[name]
        if (control.readOnly) {
          if (control.value.normalize('NFKC') !== value.normalize('NFKC')) differentUnit = true
          return
        }
        if (edited.has(control) || control.value) return
        control.value = value
        if (control.value) autofilled.set(control, control.value)
      }
      for (const key of permitProjectFields) prefill(key, fields[key])
      for (const key of Object.keys(partyTypes)) {
        prefill(key + '_name', fields[key]?.name)
        prefill(key + '_credit_code', fields[key]?.credit_code)
      }
      const missing = [...form.querySelectorAll('input[required]')].filter((control) => !control.value).length
      const anyRecognized = Object.keys(fields).length > 0
      if (differentUnit) {
        hint.textContent = '许可证识别结果与当前账号的单位资料有差异，请对照原件核对本单位信息。'
        hint.classList.add('red')
      } else if (!anyRecognized) {
        hint.textContent = '未识别到可预填字段，请对照原件手动填写，或更换更清晰的文件。'
      } else {
        const result = autofilled.size ? `已预填 ${autofilled.size} 项，请对照原件核对。` : '已识别许可证，请对照原件核对已填内容。'
        hint.textContent = result + (missing ? `还需补填 ${missing} 项必填信息。` : '')
      }
    } catch (error) {
      if (requestRevision !== revision || !form.isConnected) return
      hint.textContent = '自动识别未完成。' + error.message + '也可对照原件手动填写。'
      hint.classList.add('red')
    } finally {
      if (requestRevision === revision && form.isConnected) recognizing = createButton.disabled = false
    }
  }
  form.onsubmit = (event) => {
    event.preventDefault()
    if (recognizing) return
    busy(event.submitter, async () => {
      const data = new FormData(form)
      const project = {}
      for (const key of permitProjectFields) {
        project[key] = data.get(key)?.trim() || null
      }
      for (const key of Object.keys(partyTypes)) {
        project[key] = { name: data.get(key + '_name'), credit_code: data.get(key + '_credit_code') }
        const phone = data.get(key + '_phone')?.trim()
        if (phone) {
          project[key].phone = phone
          verification.append(key, project[key])
        }
      }
      const request = new FormData()
      request.append('permit', data.get('permit'))
      request.append('project', JSON.stringify(project))
      input.disabled = true
      try {
        const { project_id } = await api('/projects', request)
        if (form.isConnected) go('project', project_id)
      } catch (error) {
        if (!verification.showError(error.message)) throw error
      } finally {
        input.disabled = false
      }
    })
  }
  return () => {
    verification.dispose()
    revision++
    if (previewUrl) URL.revokeObjectURL(previewUrl)
  }
}

function equipmentSection(id, devices, inspect, manage) {
  const labels = { camera: '摄像头', image: '本地图片', video: '本地视频', legacy: '原有绑定' }
  const controls = manage ? `<div class="row wrap">
    ${btn('deviceImport', '批量导入', 'cloud-upload')}${btn('deviceAdd', '添加设备', 'plus', 'primary')}
  </div>` : ''
  const rows = devices.map((d) => {
    const view = d.equipment_id && d.active ? monitorLink(id, d.equipment_id) : ''
    const start = d.equipment_id && inspect && d.active
      ? `<button class="link" data-action="create" data-device="${esc(d.equipment_id)}" data-value="${esc(id)}">指定巡检</button>` : ''
    const actions = manage ? btn('deviceEdit', '编辑', '', 'link', d.id)
      + btn('deviceToggle', d.active ? '停用' : '启用', '', 'link', d.id)
      + btn('deviceDelete', '删除', '', 'danger', d.id) : ''
    const status = d.equipment_status ?? '默认启用'
    const statusText = status === '1' ? '在线' : status === '0' ? '离线' : status
    const source = d.kind === 'camera' ? '实时抓拍' : d.equipment_url
    return [
      `<strong>${esc(d.equipment_id || '编号未登记')}</strong>`,
      esc(d.equipment_position || '未登记'),
      `<span class="deviceState ${d.active ? 'green' : 'muted'}">${icon(d.active ? 'circle-check' : 'circle-x', 16)}${esc(statusText || '未登记')}</span>`,
      `<span>${esc(labels[d.kind] || '媒体')}<small>${esc(source || '未绑定')}</small></span>`,
      `<div class="row wrap deviceActions">${view + start + actions || '—'}</div>`,
    ]
  })
  return `<section class="equipmentSection"><div class="sectionTitle split wrap"><h2>设备与媒体</h2>${controls}</div>
    <div class="deviceResult" role="status"></div>
    ${panel(rows.length ? table(['设备编号', '安装位置', '登记状态', '绑定媒体', '操作'], rows)
      : empty('项目暂未绑定设备', manage ? '可添加摄像头、本地图片或视频，也可以批量导入 Excel 表格。' : '', '', 'cctv'))}
    </section>`
}

export async function project({ page, id, active, header }) {
  const configure = can('configure_people', id)
  const authorized = admin() || configure || can('dispatch', id)
  const inspect = can('inspect', id)
  const manage = can('manage_equipment', id)
  const [data, devices, team, editor] = await Promise.all([
    api('/projects'),
    api(projectPath(id) + '/equipment'),
    authorized ? api(projectPath(id) + '/members') : [],
    manage ? import('./equipment.js') : null,
  ])
  if (!active()) return
  const p = data.find((p) => p.project_id === id)
  if (!p) throw Error('项目不存在')
  const onboarding = p.created_by ? await api(projectPath(id) + '/onboarding') : null
  if (!active()) return
  projectsData = data
  members = team
  projectParties = onboarding?.parties || []
  header(
    projectName(p),
    editButton('projectEdit', id) +
      (devices.length ? monitorLink(id) : '') +
      (can('progress', id) ? btn('projectProgress', '整改进度', 'chart-no-axes-column', '', id) : '') +
      (p.device_count && inspect ? btn('create', '新建巡检', 'plus', 'primary', id) : ''),
  )
  page.innerHTML = `<section class="panel padded">${info({ 项目编号: id, 市: p.city || '未登记', 区: p.district || '未登记', 监理单位: p.parties?.['监理单位'], 施工单位: p.parties?.['施工企业'], 项目状态: p.project_status, 项目地址: p.project_address, 工程类型: p.project_type, 施工阶段: p.process_status, 施工许可证编号: p.construction_permit, 工期: (p.start_date || '待定') + ' 至 ' + (p.end_date || '待定'), 安责险: p.is_az == null ? '未登记' : p.is_az ? '有' : '无', 随机抽检: enabled(p.inspection_enabled), 项目经理审核: p.is_eav ? '需要' : '无需' })}
  ${onboarding?.permit ? btn('permitDownload', '下载施工许可证', 'download', '', id) : ''}</section>
  ${staffingNotice([p], false)}
  ${equipmentSection(id, devices, inspect, manage)}
  ${onboarding ? `<h2>三方人员配置</h2>${panel(table(['参建角色', '单位名称', '人员配置'], onboarding.parties.map((party) => [
    partyLabel(party.org_type), esc(party.name), party.configured ? '已配置' : '待配置',
  ])))}` : ''}
  ${authorized ? `<div class="split wrap sectionTitle"><h2>项目成员</h2><div class="row wrap">${configure
    ? btn('grant', '添加已有人员', 'users') + btn('newProjectMember', '新建人员', 'user-round-plus')
    : admin() ? btn('grant', '授权岗位', 'plus') : ''}</div></div>` + panel(
    table(
      ['姓名', '所属单位', '岗位', '清单通知', '操作'],
      team.map((m, i) => [
        esc(m.real_name), esc(m.org_name || '平台'), roles[m.role_code], m.receive_notice ? '接收' : '不接收',
        admin() || (configure && m.org_id === state.user.org_id)
          ? btn('grant', '编辑', '', 'link', i) + btn('revoke', '撤销', '', 'danger', i) : '—',
      ]),
      '暂无有效授权',
    ),
  ) : ''}`
  return editor?.bindEquipment(p, devices, page, active)
}
actions.permitDownload = async (id) => {
  const [{ permit }, blob] = await Promise.all([api(projectPath(id) + '/onboarding'), api(projectPath(id) + '/permit')])
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = permit.file_name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
actions.projectProgress = (id) => go('progress', id)
actions.projectEdit = (id) => {
  if (state.route !== 'project' || state.id !== id || $('#page .loading')) return
  const p = projectsData.find((x) => x.project_id === id)
  if (!p) return
  const states = ['未开工', '在建', '停工', '竣工']
  // 保留历史档案的未知状态。只有用户主动选择合法状态才提交变化。
  const statusOptions = (states.includes(p.project_status) ? '' : opt('', p.project_status || '未登记', true)) +
    states.map(k => opt(k, k, p.project_status === k)).join('')
  const editor = dialog(
    '编辑项目',
    `<div class="fields">
  ${field('项目编号', 'project_id', id, 'readonly')}${field('项目名称', 'project_name', p.project_name, 'required maxlength="255"')}
  ${optional('市', 'city', p.city)}${optional('区', 'district', p.district)}
  ${p.project_status !== pendingPeople ? select('项目状态', 'project_status', statusOptions, '') : ''}
  ${optional('项目地址', 'project_address', p.project_address)}${optional('工程类型', 'project_type', p.project_type)}${optional('施工阶段', 'process_status', p.process_status)}
  ${optional('开工日期', 'start_date', p.start_date, 'date')}${optional('计划竣工日期', 'end_date', p.end_date, 'date')}
  ${p.created_by ? field('施工许可证编号', 'archived_permit', p.construction_permit, 'readonly') : optional('施工许可证编号', 'construction_permit', p.construction_permit)}
  ${select('安责险', 'is_az', opt('', '未登记') + opt('1', '有', p.is_az === 1) + opt('0', '无', p.is_az === 0), '')}
  ${check('允许随机抽检', 'inspection_enabled', p.inspection_enabled ?? true)}${check('项目经理审核', 'is_eav', p.is_eav ?? true)}</div>`,
    async (values, data) => {
      const changes = {}
      for (const field of editor.querySelectorAll('[name]:not([readonly])')) {
        const key = field.name
        if (data.get(key) === initial.get(key)) continue
        const value = values[key]
        if (field.type === 'checkbox') changes[key] = field.checked
        else if (key === 'is_az') changes[key] = value === '' ? null : value === '1'
        else changes[key] = value === '' ? null : value
      }
      if (!Object.keys(changes).length) return
      await api(projectPath(id), changes, 'PUT')
      go('project', id)
    },
  )
  const initial = new FormData($('form', editor))
}
async function grant(data) {
  await api(projectPath(state.id) + '/members', data, 'PUT')
  state.user = await api('/users/me')
  reload()
}
actions.grant = async (i) => {
  const m = members[i]
  const pid = state.id
  const linked = new Set(projectParties.map((party) => party.org_id))
  const people = (await api('/users')).filter((u) => u.enabled && (!m || u.id === m.user_id) &&
    (!linked.size || (linked.has(u.org_id) && u.account_level === 2)))
  if (state.id !== pid || state.route !== 'project') return
  if (!people.length) {
    message(admin() ? '请先由参建单位主账号创建二级账号。' : '本单位暂无可用人员账号，请选择“新建人员”。')
    return
  }
  const d = dialog(
    m ? '编辑岗位通知' : can('configure_people', pid) ? '添加已有人员' : '授权岗位',
    `<p class="wide muted">项目：${esc(projectName(projectsData.find((p) => p.project_id === pid)))}</p>` + select(
      '成员',
      'user_id',
      people
        .map((u) => opt(u.id, [u.real_name, u.org_name || '平台', u.username].join(' · ')))
        .join(''),
    ) +
      select('岗位', 'role', '') +
      check('接收清单通知', 'receive_notice', m?.receive_notice ?? true),
    (v) => grant({ user_id: +v.user_id, role: v.role, receive_notice: !!v.receive_notice, enabled: true }),
  )
  const user = $('[name=user_id]', d)
  const role = $('[name=role]', d)
  user.onchange = () => {
    const unit = people.find((p) => p.id === +user.value)?.role_type
    role.innerHTML = Object.entries(roles)
      .filter(([key]) => key !== 'regulator' && (m ? m.role_code === key : !roleUnits[key] || unit === roleUnits[key]))
      .map(([key, label]) => opt(key, label)).join('')
  }
  user.onchange()
}
actions.newProjectMember = async () => {
  const pid = state.id
  const version = state.version
  if (!can('configure_people', pid)) return
  const projects = await api('/users/assignment-options')
  if (state.version !== version) return
  const project = projects.find((p) => p.project_id === pid)
  if (!project?.roles.length) throw Error('当前项目暂无本单位可配置的岗位。')
  dialog(
    '新建项目人员',
    `<p class="wide muted">项目：${esc(projectName(project))}</p>` + field('真实姓名', 'real_name', '', 'required maxlength="50"') +
      phoneInput() +
      '<p class="help">手机号是登录账号。创建成功后可在人员详情中签发一次性激活码。</p>' +
      select('项目岗位', 'role', opt('', '请选择岗位') + project.roles.map((role) => opt(role, roles[role])).join('')) +
      check('接收清单通知', 'receive_notice'),
    async (v) => {
      await api('/users', {
        real_name: v.real_name,
        phone: v.phone,
        assignments: [{ project_id: pid, role: v.role, receive_notice: !!v.receive_notice }],
      })
      reload()
    },
    '创建并分配岗位',
  )
}
actions.revoke = (i) => {
  const m = members[i]
  dialog(
    '撤销岗位授权？',
    `将撤销 ${esc(m.real_name)} 在${esc(projectName(projectsData.find((p) => p.project_id === state.id)))}的${roles[m.role_code]}岗位权限。`,
    () => grant({ user_id: m.user_id, role: m.role_code, enabled: false }),
    '确认撤销',
  )
}
export async function configs({ page, active, header }) {
  header('抽检规则', admin() ? btn('rule', '新增规则', 'plus', 'primary') : '')
  const data = await api('/inspection/configs')
  if (!active()) return
  rules = data
  page.innerHTML = panel(
    table(
      ['规则名称', '项目数', '每项目设备', '排除天数', '状态', '操作'],
      data.map((c, i) => [
        esc(c.config_name),
        c.project_count,
        c.device_count || '全部有效设备',
        c.exclude_recent_days,
        enabled(c.enabled),
        (c.enabled
          ? `<button data-action="create" class="link" data-config="${c.id}">按规则抽检</button>`
          : '') + editButton('rule', i),
      ]),
      '暂无抽检规则',
    ),
  )
}
actions.rule = (i) => {
  const r = rules[i] || {}
  dialog(
    r.id ? '编辑抽检规则' : '新增抽检规则',
    field('规则名称', 'config_name', r.config_name, 'required maxlength="120"') +
      positive('抽取项目数', 'project_count', r.project_count || 1) +
      positive('每项目设备上限（留空表示全部）', 'device_count', r.device_count, '') +
      field(
        '排除最近已抽检的天数',
        'exclude_recent_days',
        r.exclude_recent_days || 0,
        'required min="0" max="3650"',
        'number',
      ) +
      check('启用规则', 'enabled', r.enabled ?? true),
    async (v) => {
      await api(
        '/inspection/configs' + (r.id ? '/' + r.id : ''),
        {
          ...v,
          project_count: +v.project_count,
          device_count: +v.device_count || null,
          exclude_recent_days: +v.exclude_recent_days,
          enabled: !!v.enabled,
        },
        r.id ? 'PUT' : 'POST',
      )
      reload()
    },
  )
}
let pending = []
export async function people({ page, active, header }) {
  if (state.user.account_level === 2) {
    page.innerHTML = panel(empty('需要管理权限', '二级账号没有人员管理权限。'))
    return
  }
  const manageAccounts = state.user.account_level === 0 || admin()
  const [data, org, requests] = await Promise.all([
    api('/users'),
    manageAccounts ? api('/organizations') : [],
    manageAccounts ? api('/auth/requests') : [],
  ])
  if (!active()) return
  users = data
  orgs = org
  pending = requests
  header(
    '单位与人员',
    manageAccounts
      ? admin() && availableUnits().length
        ? btn('user', '开通主账号', 'user-round-plus', 'primary')
        : ''
      : btn('user', '创建二级账号', 'user-round-plus', 'primary'),
  )
  const queue = requests.length
    ? `<h2>待审核注册 · ${requests.length}</h2>` +
      panel(
        table(
          ['申请人', '申请单位', '统一社会信用代码', '申请日期', '操作'],
          requests.map((r) => [
            esc(r.real_name) + '<small>' + esc(r.username) + '</small>',
            esc(r.org_name) + '<small>' + esc(r.org_type) + '</small>',
            esc(r.credit_code),
            esc(r.created_at.slice(0, 10)),
            btn('reviewUser', '审核', '', 'link', r.id),
          ]),
        ),
      )
    : ''
  page.innerHTML =
    queue +
    `
    <div class="peopleTools split wrap">
      ${manageAccounts ? `<div class="seg" aria-label="角色类型">${['全部', ...orgTypes].map((t, i) => `<button data-type="${i ? t : ''}" aria-pressed="${!i}">${t}</button>`).join('')}</div>` : `<h2>${esc(state.user.org_name)}</h2>`}
      <label class="search">${icon('search', 17)}<input type="search" id="findUser" aria-label="搜索姓名、账号或单位" placeholder="搜索姓名、账号或单位"></label>
    </div>
    <section id="peopleRows" class="panel"></section>` +
    (manageAccounts
      ? `<div class="split sectionTitle"><h2>单位档案</h2>${btn('org', '登记单位', 'plus')}</div>` +
        panel(
          table(
            ['编号', '单位名称', '统一社会信用代码', '角色类型', '主账号', '人员数量'],
            orgs.map((o) => [
              o.id,
              esc(o.name),
              esc(o.credit_code || '未登记'),
              esc(o.org_type),
              esc(
                users.find((u) => u.org_id === o.id && u.account_level === 1)?.username ||
                  (pending.some((r) => r.org_name === o.name) ? '待审核' : '未开通'),
              ),
              users.filter((u) => u.org_id === o.id).length + ' 人',
            ]),
            '暂未登记单位',
          ),
        )
      : '')
  function draw() {
    const type = $('.peopleTools [aria-pressed=true]')?.dataset.type
    const q = $('#findUser').value.trim().toLowerCase()
    const visible = users.filter(
      (u) =>
        (!type || type === u.role_type) &&
        [u.username, u.real_name, u.org_name, u.phone].some((v) => v?.toLowerCase().includes(q)),
    )
    $('#peopleRows').innerHTML = table(
      ['姓名 / 账号', '所属单位', '账号级别', '最近登录', '操作'],
      visible.map((u) => [
        '<b>' + esc(u.real_name) + '</b><small>' + esc(u.username) + '</small>',
        esc(u.org_name || '平台') + '<small>' + esc(u.role_type) + '</small>',
        levels[u.account_level] +
          (!u.enabled
            ? '<small class="red">已停用</small>'
            : u.account_level === 1
              ? u.role_type === '住建局'
                ? '<small>监管权限</small>'
                : `<small>${u.child_user_ids.length} 个子账号</small>`
              : ''),
        esc(u.login_date || '暂无记录'),
        btn('person', '详情', 'chevron-right', 'link', u.id),
      ]),
      '没有匹配的人员',
    )
  }
  $('#findUser').oninput = draw
  $('.peopleTools').onclick = (e) => {
    if (e.target.dataset.type === undefined) return
    page.querySelectorAll('[data-type]').forEach((b) => b.setAttribute('aria-pressed', b === e.target))
    draw()
  }
  draw()
}
function personName(id) {
  const u = users.find((u) => u.id === id)
  return u ? u.real_name + '（' + u.username + '）' : '—'
}
actions.person = (id) => {
  const u = users.find((u) => u.id === +id)
  const canActivate = u.enabled && !u.has_password && u.id !== state.user.id &&
    ((u.account_level === 1 && (state.user.account_level === 0 || admin())) ||
      (u.account_level === 2 && u.parent_user_id === state.user.id && state.user.account_level === 1))
  const canRotate = state.user.account_level !== 0 && u.account_level && u.id !== state.user.id &&
    (admin() || u.parent_user_id === state.user.id)
  dialog(
    '人员详情',
    info({
      姓名: u.real_name,
      用户名: u.username,
      手机号码: u.phone || '未填写',
      所属单位: u.org_name || '平台',
      角色类型: u.role_type,
      账号级别: levels[u.account_level],
      账号状态: enabled(u.enabled),
      注册日期: u.crate_date,
      最近登录: u.login_date || '暂无记录',
      上级账号: u.parent_user_id ? personName(u.parent_user_id) : null,
      子账号:
        u.account_level === 1
          ? u.role_type === '住建局'
            ? '不设二级账号'
            : u.child_user_ids.map(personName).join('、') || '无'
          : null,
      项目与岗位:
        u.assignments
          ?.map(
            (a) =>
              projectLabel(a) +
              ' · ' +
              jobLabel(a.role) +
              (noticeRoles.has(a.role) && !a.receive_notice ? '（不接收清单通知）' : ''),
          )
          .join('\n') || '暂未分配',
    }) + (state.user.account_level === 0 && u.account_level > 0 && u.enabled
      ? btn('editContactPhone', '修改联系手机号', 'pencil', 'link', id) : '') +
      (canActivate ? btn('issueActivation', '签发激活码', 'lock-keyhole', '', id) : '') +
      (canRotate ? btn('rotate', '重置个人令牌', 'rotate-cw', '', id) : ''),
  )
}
actions.editContactPhone = (id, button) => {
  const u = users.find(person => person.id === +id)
  const parent = button.closest('dialog')
  const previous = u.phone
  dialog('修改联系手机号',
    info({ 单位: u.org_name, 姓名: u.real_name, 当前手机号: previous || '未登记' }) +
    phoneInput() + '<p class="help">请核实号码归属。后续短信会发往新号码，登录账号和密码保持不变。</p>',
    async ({ phone }) => {
      await api('/users/' + u.id + '/notification-phone', { phone, previous }, 'PUT')
      if (parent?.open) { parent.close(); reload() }
    }, '保存手机号')
}
function availableUnits() {
  return orgs.filter(
    (o) =>
      !users.some((u) => u.org_id === o.id && u.account_level === 1) &&
      !pending.some((r) => r.org_name === o.name),
  )
}
actions.reviewUser = (id) => {
  const r = pending.find((row) => row.id === +id)
  const orgId = orgs.find((o) => o.name === r.org_name)?.id
  const details = info({
    申请人: r.real_name,
    用户名: r.username,
    手机号码: r.phone,
    角色类型: r.org_type,
    单位名称: r.org_name,
    统一社会信用代码: r.credit_code,
    账号级别: levels[r.account_level],
  })
  dialog(
    '审核主账号申请',
    details +
      select('审核意见', 'decision', opt('', '请选择') + opt('yes', '通过') + opt('no', '驳回')) +
      `<p class="note">${!orgId ? '通过时将登记该单位。' : ''}${r.org_type === '住建局' ? '住建局仅设一级账号，负责监管和发起巡检。监理单位负责人交接清单并审核整改。' : '主账号可创建二级账号，并分配本单位已有的项目岗位。'}</p>`,
    async (v) => {
      const approved = v.decision === 'yes'
      await api('/auth/requests/' + id + '/review', { approved })
      reload()
    },
    '确认审核',
  )
}
actions.org = () =>
  dialog(
    '登记单位',
    field('单位名称', 'name') +
      creditInput() +
      select('角色类型', 'org_type', orgTypes.map((t) => opt(t, t)).join('')),
    async (v) => {
      await api('/organizations', v)
      reload()
    },
  )
function showToken(data) {
  reload()
  dialog(
    '请保存个人访问令牌',
    `<p>账号 #${data.user_id} 的令牌仅显示一次，请通过安全渠道交给本人。</p><textarea readonly rows="3" aria-label="个人访问令牌">${esc(data.access_token)}</textarea>${btn('copy', '复制', 'copy')}`,
  )
}
const noticeRoles = new Set(['manager', 'safety', 'dispatcher', 'owner_lead', 'chief_supervisor', 'supervisor'])
const jobLabel = (role) => roles[role]
const projectLabel = (p) =>
  projectName(p)

const noteTitles = {
  logs: {
    title: '巡查日志',
    action: '记录巡查',
    empty: '还没有巡查记录',
    emptyHint: '记录现场情况与发现的问题后，这里会按时间显示。',
    label: '巡查情况',
    placeholder: '填写巡查时间、现场部位、发现的问题和已采取的措施。',
    search: '搜索巡查内容或记录人',
    filter: '筛选巡查项目',
    symbol: 'clipboard-list',
  },
  opinions: {
    title: '核查意见',
    action: '提交核查意见',
    empty: '还没有核查意见',
    emptyHint: '提交现场核查情况与处理意见后，这里会按时间显示。',
    label: '核查意见',
    placeholder: '填写核查对象、现场核实情况、处理意见和后续要求。',
    search: '搜索核查内容或提交人',
    filter: '筛选核查项目',
    symbol: 'file-text',
  },
}
const noteFilters = new Map()
function noteCriteria(kind) {
  const key = `${state.user?.id ?? 'anonymous'}:${kind}`
  if (!noteFilters.has(key)) noteFilters.set(key, { project: '', q: '', page: 1 })
  return noteFilters.get(key)
}
const noteDraftKey = (userId, kind) => `note-draft:${userId}:${kind}`
function readNoteDraft(userId, kind) {
  if (!userId) return null
  try {
    const raw = sessionStorage.getItem(noteDraftKey(userId, kind))
    if (!raw) return null
    const draft = JSON.parse(raw)
    if (!draft || typeof draft.content !== 'string' || Date.now() - Number(draft.savedAt) > 24 * 60 * 60 * 1000) {
      sessionStorage.removeItem(noteDraftKey(userId, kind))
      return null
    }
    return { content: draft.content, project: String(draft.project || '') }
  } catch {
    return null
  }
}
function writeNoteDraft(userId, kind, draft) {
  if (!userId) return
  try { sessionStorage.setItem(noteDraftKey(userId, kind), JSON.stringify({ ...draft, savedAt: Date.now() })) } catch {}
}
function clearNoteDraft(userId, kind) {
  if (!userId) return
  try { sessionStorage.removeItem(noteDraftKey(userId, kind)) } catch {}
}
function saveOpenNoteDraft(event) {
  const userId = event.detail?.userId
  const d = $('dialog[open][data-note-kind]')
  if (!userId || !d) return
  const content = $('textarea[name=content]', d)?.value ?? ''
  const project = $('[name=project]', d)?.value ?? ''
  if (!content.trim() && !project) return
  writeNoteDraft(userId, d.dataset.noteKind, { content, project })
  d.dataset.preserveNoteDraft = 'true'
}
const clearNoteFilters = () => noteFilters.clear()
window.addEventListener('identity', saveOpenNoteDraft)
window.addEventListener('identity', clearNoteFilters)
window.addEventListener('pagehide', clearNoteFilters)
const noteDay = (value) => (value ? value.slice(0, 10) : '')
const noteTime = (value) => (value ? value.slice(11, 16) : '')

function noteEntry(row, meta) {
  return `<article class="noteEntry">
    <div class="noteEntryMeta">
      <span class="noteEntryIcon">${icon(meta.symbol, 20)}</span>
      <time datetime="${esc(row.created_at)}">${esc(noteTime(row.created_at))}</time>
    </div>
    <div class="noteEntryBody">
      <div class="noteEntryHead">
        <a class="projectLink" href="#project/${path(row.project_id)}">${esc(projectName(row))}</a>
        <span>${esc(row.real_name)}<small>${esc(row.org_name || '单位未登记')}</small></span>
      </div>
      <p>${esc(row.content)}</p>
    </div>
  </article>`
}

export function notes(kind) {
  return async ({ page, active, header }) => {
    const meta = noteTitles[kind]
    const criteria = noteCriteria(kind)
    const projects = (await api('/projects')).filter((p) => can(kind, p.project_id))
    if (!active()) return
    if (criteria.project && !projects.some((p) => p.project_id === criteria.project)) criteria.project = ''
    const labels = projectLabels(projects)
    const canAdd = projects.length > 0
    header(meta.title, canAdd ? btn('addNote', meta.action, 'plus', 'primary', kind) : '')
    page.innerHTML = `<section class="noteBook" aria-label="${esc(meta.title)}">
      <div class="noteTools">
        <label class="search noteSearch">${icon('search', 17)}<input type="search" id="noteSearch" maxlength="100" value="${esc(criteria.q)}" aria-label="${esc(meta.search)}" placeholder="${esc(meta.search)}"></label>
        <label class="noteProject">${icon('list-filter', 17)}<select id="noteProject" aria-label="${esc(meta.filter)}">${opt('', '全部项目', !criteria.project)}${projects.map((p) => opt(p.project_id, labels.get(p.project_id), criteria.project === p.project_id)).join('')}</select>${icon('chevron-down', 15)}</label>
        <span class="noteCount" id="noteCount" role="status"></span>
      </div>
      <section class="panel noteList" id="noteList">${loading}</section>
      <div id="notePager" class="split notePager"></div>
    </section>`
    const list = $('#noteList', page)
    const count = $('#noteCount', page)
    const pager = $('#notePager', page)
    let timer, sequence = 0
    async function update() {
      clearTimeout(timer)
      const current = ++sequence
      list.setAttribute('aria-busy', 'true')
      try {
        const data = await api('/project-notes?' + new URLSearchParams({
          kind,
          project_id: criteria.project,
          q: criteria.q,
          page: criteria.page,
        }))
        if (!active() || current !== sequence) return
        const filtered = Boolean(criteria.project || criteria.q.trim())
        let lastDay = ''
        list.innerHTML = data.items.length
          ? data.items.map((row) => {
              const day = noteDay(row.created_at)
              const heading = day !== lastDay ? `<h2 class="noteDay">${date(row.created_at).slice(0, 10)}</h2>` : ''
              lastDay = day
              return heading + noteEntry(row, meta)
            }).join('')
          : empty(filtered ? '没有匹配的记录' : meta.empty, filtered ? '请调整项目或搜索关键词。' : meta.emptyHint,
              filtered ? btn('clearNotes', '清除筛选', '', '', kind) : canAdd ? btn('addNote', meta.action, 'plus', '', kind) : '', filtered ? 'search' : meta.symbol)
        count.textContent = `共 ${data.total} 条`
        list.removeAttribute('aria-busy')
        pager.innerHTML = data.total > data.size
          ? `<span>第 ${data.page} / ${Math.ceil(data.total / data.size)} 页</span><div class="row">
              <button type="button" aria-label="上一页" data-step="-1" ${data.page === 1 ? 'disabled' : ''}>${icon('chevron-left')}</button>
              <button type="button" aria-label="下一页" data-step="1" ${data.page * data.size >= data.total ? 'disabled' : ''}>${icon('chevron-right')}</button></div>`
          : ''
      } catch (error) {
        if (!active() || current !== sequence) return
        list.innerHTML = empty('无法读取' + meta.title, error.message, btn('reload', '重新加载', 'refresh-cw'), 'circle-alert')
        count.textContent = ''
        pager.textContent = ''
        list.removeAttribute('aria-busy')
      }
    }
    $('#noteSearch', page).oninput = (event) => {
      criteria.q = event.target.value
      criteria.page = 1
      clearTimeout(timer)
      sequence++
      timer = setTimeout(update, 260)
    }
    $('#noteProject', page).onchange = (event) => {
      criteria.project = event.target.value
      criteria.page = 1
      update()
    }
    pager.onclick = (event) => {
      const button = event.target.closest('[data-step]')
      if (!button) return
      criteria.page += Number(button.dataset.step)
      update()
    }
    await update()
    return () => { clearTimeout(timer); sequence++ }
  }
}

actions.clearNotes = (kind) => {
  Object.assign(noteCriteria(kind), { project: '', q: '', page: 1 })
  reload()
}

actions.addNote = async (kind) => {
  const version = state.version
  const projects = (await api('/projects')).filter((p) => can(kind, p.project_id))
  if (version !== state.version) return
  const meta = noteTitles[kind]
  if (!projects.length) throw Error('暂无可记录的项目。')
  const criteria = noteCriteria(kind)
  const draftUserId = state.user?.id
  const draft = readNoteDraft(draftUserId, kind)
  const selected = criteria.project || (draft && projects.some((p) => p.project_id === draft.project) ? draft.project : '')
  const labels = projectLabels(projects)
  const d = dialog(meta.action,
    select('项目', 'project', projects.map((p) => opt(p.project_id, labels.get(p.project_id), p.project_id === selected)).join('')) +
    `<label class="wide noteComposer">${meta.label}
      <textarea rows="7" id="noteContent" name="content" maxlength="2000" aria-required="true" aria-describedby="noteHint noteCounter" placeholder="${esc(meta.placeholder)}"></textarea>
      <span class="noteComposerFoot"><small id="noteHint">请如实记录，提交后不能修改。</small><span id="noteCounter">0 / 2000</span></span>
      <span class="visuallyHidden" id="noteLimitStatus" role="status"></span>
    </label>`,
    async (v) => {
      const content = v.content.trim()
      if (!content) {
        input.setAttribute('aria-invalid', 'true')
        throw Error(`请填写${meta.label}后再提交，内容不能只包含空格。`)
      }
      await api(projectPath(v.project) + '/notes', { kind, content })
      clearNoteDraft(draftUserId, kind)
      Object.assign(criteria, { project: v.project, q: '', page: 1 })
      reload()
    }, meta.action,
  )
  d.dataset.noteKind = kind
  d.addEventListener('close', () => {
    if (d.dataset.preserveNoteDraft !== 'true') clearNoteDraft(draftUserId, kind)
  }, { once: true })
  const input = $('textarea', d)
  const counter = $('#noteCounter', d)
  const limitStatus = $('#noteLimitStatus', d)
  let announced = 0
  const sync = () => {
    const length = input.value.length
    counter.textContent = `${length} / 2000`
    input.removeAttribute('aria-invalid')
    $('.notice', d)?.remove()
    const threshold = length >= 2000 ? 2000 : length >= 1900 ? 1900 : length >= 1800 ? 1800 : 0
    if (threshold === announced) return
    announced = threshold
    limitStatus.textContent = threshold === 2000 ? '已达到 2000 个字符上限。'
      : threshold ? `还可输入 ${2000 - length} 个字符。` : ''
  }
  input.addEventListener('input', sync)
  if (draft) {
    input.value = draft.content
    sync()
  }
  sync()
  if (draft) message('已恢复上次未提交的记录，请核对项目后再提交。', d, true)
}

function assignmentFields(projects) {
  const labels = projectLabels(projects)
  const title = '<h3>所属项目与岗位权限</h3>'
  if (!projects.length)
    return title + '<p class="note">本单位暂无可分配的项目岗位。可先创建账号，再由项目参建单位主账号授权。</p>'
  return `<section class="assignments">
    <div class="split wrap">${title}<small aria-live="polite" id="selectionCount">暂不分配</small></div>
    <small>在对应项目下勾选岗位，可多选。未勾选的项目不会授权。</small>
    ${projects
      .map(
        (p, i) => `<fieldset>
      <legend>${esc(labels.get(p.project_id))}</legend>
      <div class="jobGrid">${p.roles
        .map(
          (role) => `<label class="check">
        <input type="checkbox" data-job="${esc(role)}" data-project="${i}">${esc(jobLabel(role))}</label>`,
        )
        .join('')}</div>
      <div hidden class="projectNotice"><label class="check"><input type="checkbox" checked>接收该项目的整改清单通知</label></div>
    </fieldset>`,
      )
      .join('')}
  </section>`
}
function selectedJobs(d, projects) {
  return [...d.querySelectorAll('[data-job]:checked')].map((input) => ({
    project_id: projects[input.dataset.project].project_id,
    role: input.dataset.job,
    receive_notice:
      !noticeRoles.has(input.dataset.job) || $('.projectNotice input', input.closest('fieldset')).checked,
  }))
}
actions.user = async () => {
  const primary = admin()
  const version = state.version
  const projects = primary ? [] : await api('/users/assignment-options')
  if (version !== state.version) return
  const unit = primary
    ? select(
        '所属单位',
        'org_id',
        availableUnits()
          .map((o) => opt(o.id, o.name + ' · ' + o.org_type))
          .join(''),
      )
    : info({ 所属单位: state.user.org_name, 上级账号: state.user.username })
  const d = dialog(
    primary ? '开通主账号' : '创建二级账号',
    unit +
      '<div class="fields accountIdentity">' +
      field('用户名', 'username', '', 'required maxlength="255"') +
      field('真实姓名', 'real_name', '', 'required maxlength="50"') +
      phoneInput(false) +
      '</div><div class="fields">' +
      field(
        '初始密码',
        'password',
        '',
        'required minlength="8" maxlength="128" autocomplete="new-password" placeholder="8 至 128 个字符"',
        'password',
      ) +
      field('确认密码', 'confirm', '', 'required maxlength="128" autocomplete="new-password"', 'password') +
      '</div>' +
      (primary
        ? '<p class="note">住建局一级账号负责监管和发起巡检，监理单位负责人负责交接和审核。各参建单位主账号可在项目详情配置本单位人员。</p>'
        : assignmentFields(projects)),
    async (v, fd, formDialog) => {
      if (!v.password.trim() || v.password !== v.confirm) throw Error('请确认密码非空，且两次输入一致。')
      delete v.confirm
      if (primary) v.org_id = +v.org_id
      else v.assignments = selectedJobs(formDialog, projects)
      const result = await api('/users', { ...v, phone: v.phone || null })
      showToken(result)
    },
    primary ? '开通主账号' : '创建二级账号',
    primary ? '' : 'childAccount',
  )
  if (!primary && projects.length)
    $('.assignments', d).onchange = (e) => {
      const group = e.target.closest('fieldset')
      $('.projectNotice', group).hidden = ![...group.querySelectorAll('[data-job]:checked')].some((input) =>
        noticeRoles.has(input.dataset.job),
      )
      const selected = selectedJobs(d, projects)
      const count = new Set(selected.map((a) => a.project_id)).size
      $('#selectionCount', d).textContent = selected.length
        ? `已选 ${count} 个项目 · ${selected.length} 项授权`
        : '暂不分配'
    }
}
actions.issueActivation = (id) => {
  const user = users.find((u) => u.id === +id)
  dialog(
    '签发一次性激活码',
    `<p>请核实 ${esc(user.real_name)} 的身份。重新签发会使之前的激活码失效。</p>`,
    async () => {
      const { code } = await api('/auth/activation-codes/' + id, {})
      dialog(
        '激活码仅显示一次',
        `<p>请单独交给本人。使用账号 ${esc(user.username)} 在登录页选择“首次激活”，24 小时内设置密码。</p>
        <textarea readonly rows="2" aria-label="一次性激活码">${esc(code)}</textarea>${btn('copy', '复制激活码', 'copy')}`,
      )
    },
    '确认签发',
  )
}
actions.rotate = (id) =>
  dialog(
    '重置个人令牌？',
    `重置后，${esc(users.find((u) => u.id === +id)?.real_name)} 的旧令牌与当前密码会话立即失效，原密码仍可登录。`,
    async () => {
      showToken(await api('/users/' + id + '/rotate-token', {}))
    },
    '确认重置',
  )
