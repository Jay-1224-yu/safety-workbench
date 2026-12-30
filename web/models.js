import { $, actions, api, busy, can, dialog, esc, icon, message, opt, select, state, submit, tool } from './base.js'

const names = {
  'qwen3.8-flash': '千问 Qwen3.8-Flash',
  'deepseek-flash': 'DeepSeek V4.1 Flash',
}
export const modelName = (id) => document.body.dataset.demo && id
  ? '演示预设（未调用云端模型）'
  : names[id] || id || '未记录'
const modelOptions = (config, selected) =>
  (document.body.dataset.demo ? [selected || config.inspection_model || config.models[0]] : config.models).map((id) => opt(id, modelName(id), selected === id)).join('')
const settingsUrl = '/ai/models/settings'
const defaultFields = (config) =>
  select('默认巡检模型', 'inspection_model', modelOptions(config, config.inspection_model)) +
  select('默认整改复核模型', 'recheck_model',
    opt('inspection', '沿用巡检模型', !config.recheck_model) + modelOptions(config, config.recheck_model))
const saveDefaults = (values, revision) => api(settingsUrl, {
  inspection_model: values.inspection_model,
  recheck_model: values.recheck_model === 'inspection' ? null : values.recheck_model,
  revision,
}, 'PUT')

actions.configureInspection = async (_, button) => {
  const parent = button.closest('dialog')
  const current = $('select[name=model]', parent)
  const manage = can('ai-models')
  const config = await api(manage ? settingsUrl : '/ai/models')
  if (!parent.open) return
  const settings = dialog(
    'AI 模型配置',
    (manage
      ? '<p>保存后将更新系统默认值，并将默认巡检模型用于本批次。返回后仍可单独改选。</p>' + defaultFields(config)
      : select('本批次巡检模型', 'model', modelOptions(config, current.value)) +
        '<p>仅对本批次生效，不影响其他巡检。</p>') +
      '<p class="muted">千问由阿里云百炼提供，DeepSeek 直连官方服务。确认发起后才会发送现场图片。</p>',
    async (values) => {
      const selected = manage ? (await saveDefaults(values, config.revision)).inspection_model : values.model
      if (!parent.open) return
      current.value = selected
      $('[data-model-status]', parent).textContent = manage ? '已保存系统默认值并应用到本批次。' : '已应用到本批次。'
    },
    manage ? '保存并应用' : '应用到本批次',
  )
  settings.addEventListener('close', () => { if (parent.open) button.focus() })
}

// 每次打开操作表单都重新读取。选定后发送具体模型，不依赖提交时的全局配置。
export async function modelField({ review = false, batch = false, original, pending, schedule = false } = {}) {
  const version = state.version
  const config = await api('/ai/models')
  if (version !== state.version) return null
  const selected = review
    ? pending || config.recheck_model || (batch ? 'inspection' : original) || config.inspection_model
    : config.inspection_model
  const follow = batch ? opt('inspection', '分别沿用各批次的巡检模型', selected === 'inspection')
    : schedule ? opt('default', '每次执行时使用系统默认模型') : ''
  return select(review ? 'AI 复核模型' : '巡检模型', 'model', follow + modelOptions(config, selected))
}

export async function modelSettings({ page, active }) {
  let config = await api(settingsUrl)
  if (!active()) return
  page.innerHTML = `<section class="panel padded modelSettings" aria-labelledby="modelHeading">
    <div class="split"><h2 id="modelHeading">默认模型</h2>${tool('reload', '刷新配置', 'refresh-cw')}</div>
    <p class="muted">发起巡检和提交整改时可以另选模型。已发起的批次和已提交的复核不受影响。</p>
    <form>
      <div class="fields">
        ${defaultFields(config)}
      </div>
      <div class="row wrap">${submit('保存配置')}<span class="muted" role="status"></span></div>
    </form>
    <div class="modelService">
      <h3>模型服务</h3>
      <p class="muted">密钥保存在服务端。保存配置不会调用模型，实际可用性取决于服务授权和余额。</p>
      ${config.models.map((id) => `<div class="split wrap">
        <div><b>${esc(modelName(id))}</b><br><small class="muted">${id === 'deepseek-flash' ? 'DeepSeek 官方' : '阿里云百炼'} · ${esc(id)}</small></div>
        <span data-key="${esc(id)}"></span></div>`).join('')}
    </div>
  </section>`
  const form = $('form', page)
  const result = $('[role=status]', form)
  const showKey = () => {
    page.querySelectorAll('[data-key]').forEach((key) => {
      const configured = config.key_configured[key.dataset.key]
      key.className = 'status ' + (configured ? 'green' : 'amber')
      key.innerHTML = configured ? icon('circle-check', 17) + '已配置密钥' : icon('triangle-alert', 17) + '未读取到密钥'
    })
  }
  showKey()
  page.insertAdjacentHTML('beforeend', `<section class="panel padded modelSettings">
    <div class="split wrap"><h2>规范知识库</h2>
    <a class="button" href="#knowledge">管理资料和条款${icon('chevron-right', 17)}</a></div>
    <p class="muted">巡检按适用范围检索已核验的条款，整改案例仅供参考。</p></section>`)
  form.onchange = () => {
    const changed = form.elements.inspection_model.value !== config.inspection_model ||
      form.elements.recheck_model.value !== (config.recheck_model || 'inspection')
    result.textContent = changed ? '有未保存的更改' : ''
  }
  form.onsubmit = (event) => {
    event.preventDefault()
    const body = Object.fromEntries(new FormData(form))
    busy(event.submitter, async () => {
      const fields = form.querySelectorAll('select')
      fields.forEach((field) => { field.disabled = true })
      result.textContent = '正在保存…'
      $('.notice', form)?.remove()
      try {
        config = await saveDefaults(body, config.revision)
        if (!active()) return
        showKey()
        result.textContent = '配置已保存'
      } catch (error) {
        result.textContent = ''
        if (active()) message(error.message, form)
      } finally {
        fields.forEach((field) => { field.disabled = false })
      }
    })
  }
}
