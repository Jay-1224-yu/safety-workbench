import { $, api, busy, check, dialog, empty, esc, field, icon, loading, message, opt, phoneInput, select } from './base.js'

const url = '/notifications/sms'
const settingsUrl = url + '/settings'
const verificationUrl = url + '/verification'

// 号码认证与普通通知短信使用不同的签名、模板和 API，只呈现当前渠道的设置。
function numberSettings(root, active, s, saved) {
  const choices = Object.entries(s.choices).map(([id, name]) => opt(id, name + ' · ' + id, id === s.verify_template))
  const needsKey = s.credentials ? '' : 'required'
  root.innerHTML = `<form class="smsForm pnvsForm" autocomplete="off">
    <div class="pnvsHeading">
      <div class="split wrap smsHeading">
        <h2>阿里云号码认证</h2>
        <button type="submit" class="primary">保存设置</button>
      </div>
      <div role="status" class="pnvsResult">
        <span class="status ${s.verify_project ? 'green' : 'muted'}">${icon(s.verify_project ? 'circle-check' : 'circle-alert', 16)}
          建档验证${s.verify_project ? '已开启' : '未开启'}</span>
        ${saved ? '设置已保存并在本机生效。' : ''}
      </div>
    </div>
    <p class="pnvsIntro">使用<a class="link" href="https://dypns.console.aliyun.com/smsServiceOverview" target="_blank" rel="noopener noreferrer">号码认证控制台${icon('arrow-up-right', 14)}</a>的赠送签名和模板。短信发送按量计费或抵扣套餐。</p>
    ${s.version === 'unreadable' ? '<p class="notice red" role="alert">原设置无法解密，验证已暂停。请核对当前 Windows 账号。</p>' : ''}
    <fieldset>
      <legend>访问密钥</legend>
      <p>${s.credentials ? '密钥已加密保存。两项留空可保留原密钥。' : '尚未保存访问密钥，暂时无法发送验证码。请填写有号码认证发送和核验权限的 RAM 密钥。密钥由本机 Windows 账号加密保存。'}</p>
      <div class="fields">
        ${field('AccessKey ID', 'key_id', '', needsKey + ' maxlength="128" autocomplete="off" spellcheck="false" placeholder="访问密钥 ID"', 'password')}
        ${field('AccessKey Secret', 'secret', '', needsKey + ' maxlength="256" autocomplete="new-password" spellcheck="false" placeholder="访问密钥 Secret"', 'password')}
      </div>
      ${s.credentials ? check('清除本机密钥并关闭建档验证', 'forget', false) : ''}
    </fieldset>
    <fieldset>
      <legend>验证码设置</legend>
      <p>请核对赠送签名与控制台一致。验证码为 6 位数字，5 分钟内有效，60 秒后可重发。</p>
      <div class="fields">
        ${field('赠送签名', 'sign', s.sign, 'required maxlength="128" autocomplete="off" placeholder="控制台中的赠送签名"')}
        ${select('赠送模板', 'verify_template', choices.join(''))}
      </div>
      <details ${s.scheme ? 'open' : ''}><summary>认证方案${s.scheme ? '' : '（使用默认方案）'}</summary>
        ${textInput('方案名称（选填）', 'scheme', s.scheme, '留空使用默认方案', 20)}
      </details>
      ${check('新建项目时验证各参建方填写的手机号', 'verify_project', s.verify_project)}
      <p data-project-mode></p>
    </fieldset>
  </form>
  <form class="smsForm pnvsTrial" autocomplete="off">
    <fieldset>
      <legend>试发与核验</legend>
      <p data-trial-note>保存密钥后可用自己的手机号测试，无需创建项目。</p>
      <div class="fields">
        ${field('接收手机号', 'phone', '', 'required pattern="1[3-9][0-9]{9}" maxlength="11" autocomplete="off" inputmode="tel" placeholder="11 位手机号码"', 'tel')}
        <div class="partyCode"><label for="pnvsCode">短信验证码</label>
          <div class="row">
            <input id="pnvsCode" name="code" placeholder="6 位数字" required maxlength="6" pattern="[0-9]{6}" autocomplete="one-time-code" inputmode="numeric" disabled>
            <button type="button" data-pnvs-send disabled>获取验证码</button>
          </div>
        </div>
      </div>
      <div class="split wrap pnvsSave">
        <div class="pnvsResult" role="status"></div>
        <button type="submit" disabled>核验验证码</button>
      </div>
    </fieldset>
  </form>`
  const form = $('.pnvsForm', root)
  const f = form.elements
  const trial = $('.pnvsTrial', root)
  const t = trial.elements
  const note = $('[data-trial-note]', trial)
  const output = $('.pnvsResult', trial)
  const status = $('.pnvsResult', form)
  const mode = $('[data-project-mode]', form)
  const send = $('[data-pnvs-send]', trial)
  const checkCode = $('[type=submit]', trial)
  const same = () => active() && form.isConnected
  let changed = false, request, timer, loading = false
  const cooldown = new Map()
  function trialState() {
    clearTimeout(timer)
    if (!same()) return
    const now = Date.now()
    if (request && request.expires <= now) {
      request = null
      t.code.value = ''
      output.textContent = '验证码已过期，请重新获取。'
    }
    const number = t.phone.value.trim()
    const seconds = Math.ceil(((cooldown.get(number) || 0) - now) / 1000)
    const locked = changed || !s.credentials || !s.sign || !s.verify_template
    note.textContent = changed ? '请先保存更改，再试发验证码。' : locked ?
      '保存密钥后可用自己的手机号测试，无需创建项目。' : '请使用本人或已获授权的手机号。试发会产生短信费用，不会创建项目。'
    send.disabled = locked || loading || seconds > 0 || !/^1[3-9][0-9]{9}$/.test(number)
    send.textContent = seconds > 0 ? seconds + ' 秒后重发' : '获取验证码'
    t.phone.disabled = locked || loading
    t.code.disabled = locked || !request || loading
    checkCode.disabled = t.code.disabled || !/^[0-9]{6}$/.test(t.code.value)
    if (seconds > 0 || request) timer = setTimeout(trialState, 1000)
  }
  function showMode() {
    mode.textContent = f.forget?.checked ? '保存后将移除密钥，无法发送验证码。' :
      f.verify_project.checked ? '保存并启用后，建档页可向填写的手机号发送验证码。' :
        '未勾选时仅可在下方试发，建档页无法发送验证码。'
  }
  showMode()
  trialState()
  form.addEventListener('invalid', () => {
    status.className = 'pnvsResult red'
    status.textContent = !s.credentials && (!f.key_id.value || !f.secret.value) ?
      '请填写 AccessKey ID 和 AccessKey Secret。' : '请补齐赠送签名并选择模板。'
  }, true)
  form.oninput = () => {
    changed = true
    const clear = f.forget?.checked
    if (clear) {
      f.secret.value = f.key_id.value = ''
      f.verify_project.checked = false
    }
    f.key_id.disabled = f.secret.disabled = f.verify_project.disabled = Boolean(clear)
    showMode()
    status.textContent = '有更改尚未保存'
    status.className = 'pnvsResult'
    trialState()
  }
  form.onsubmit = async event => {
    event.preventDefault()
    if (form.inert || loading) return
    form.inert = true
    trial.inert = true
    status.textContent = '正在保存…'
    try {
      const next = await api(settingsUrl, {
        version: s.version, verify_provider: 'pnvs', key_id: f.key_id.value, secret: f.secret.value,
        sign: f.sign.value, scheme: f.scheme.value, verify_template: f.verify_template.value,
        forget: !!f.forget?.checked, verify_project: f.verify_project.checked,
      }, 'PUT')
      if (same()) numberSettings(root, active, next, true)
    } catch (error) {
      if (same()) {
        status.textContent = error.message
        status.className = 'pnvsResult red'
      }
    } finally {
      trial.inert = form.inert = false
    }
  }
  t.phone.oninput = () => {
    request = null
    output.textContent = t.code.value = ''
    trialState()
  }
  t.code.oninput = trialState
  async function run(action, body) {
    if (loading || changed || !same()) return
    loading = form.inert = true
    output.className = 'pnvsResult'
    output.textContent = action === 'send' ? '正在发送…' : '正在核验…'
    trialState()
    try {
      const result = await api(verificationUrl + '/' + action, { ...body, version: s.version })
      if (!same()) return
      if (action === 'send') {
        cooldown.set(body.phone, Date.now() + result.retry_after * 1000)
        request = { id: result.verification_id, expires: Date.now() + result.expires_in * 1000 }
        t.code.value = ''
        output.textContent = result.state === 'unknown' ? '提交结果待核对。如已收到验证码，可直接核验。' :
          '已向 ' + result.phone_mask + ' 提交发送请求，请查收。'
      } else if (result.verified) {
        request = null
        t.code.value = ''
        output.className = 'pnvsResult green'
        output.innerHTML = icon('circle-check', 16) + ' 手机号核验通过'
      }
    } catch (error) {
      if (same()) {
        output.className = 'pnvsResult red'
        output.textContent = error.message
      }
    } finally {
      loading = form.inert = false
      trialState()
    }
  }
  send.onclick = () => {
    const phone = t.phone.value.trim()
    if (!send.disabled && t.phone.reportValidity()) dialog('发送一条验证码？',
      `请确认已获授权向 ${esc(phone.slice(0, 3))}****${esc(phone.slice(-4))} 发送验证码。阿里云将按套餐或用量计费。`,
      () => run('send', { phone, confirmed: true }), '确认发送')
  }
  trial.onsubmit = event => {
    event.preventDefault()
    if (request && !checkCode.disabled) run('check', {
      phone: t.phone.value.trim(), verification_id: request.id, code: t.code.value,
    })
  }
}
const textInput = (label, name, value, placeholder = '', max = 128) => field(
  label, name, value || '', `maxlength="${max}" autocomplete="off" spellcheck="false" placeholder="${placeholder}"`)
const template = (label, name, value) => textInput(label, name, value, 'SMS_…', 64)
const verificationExample = '您正在进行安全监管项目建档手机验证，验证码为${code}，5分钟内有效，请勿泄露。'
const templateHint = '项目创建使用 ${project}，其余五类使用 ${project}、${number} 和 ${count}。'

function settingsForm(s) {
  const credentialHint = s.credentials ? '已保存密钥。两项留空可继续使用原密钥。' :
    '请使用专用 RAM 账号的密钥。保存后由本机 Windows 账号加密保管。'
  return `<form class="smsForm" autocomplete="off">
    <div class="split wrap smsHeading">
      <h2>阿里云短信</h2>
      <div class="row wrap">
        <button type="button" data-check-sms>${icon('shield-check', 17)}检查配置</button>
        <button type="submit" class="primary">保存设置</button>
      </div>
    </div>
    <div role="status" class="smsFeedback"></div>
    <div class="smsChecks"></div>
    <fieldset>
      <legend>签名与访问密钥</legend>
      <p>${esc(credentialHint)}</p>
      <div class="fields">
        ${field('AccessKey ID', 'key_id', '', 'autocomplete="off" spellcheck="false" maxlength="128" placeholder="访问密钥 ID"', 'password')}
        ${field('AccessKey Secret', 'secret', '', 'autocomplete="new-password" spellcheck="false" maxlength="256" placeholder="访问密钥 Secret"', 'password')}
      </div>
      ${s.credentials ? check('清除已保存的密钥并关闭收发', 'forget', false) : ''}
      ${textInput('短信签名', 'sign', s.sign, '填写已审核的签名，不含方括号')}
    </fieldset>
    <fieldset>
      <legend>项目建档验证码</legend>
      <p>开启后，填写手机号的参建方需分别验证。每次点击「获取验证码」会发出一条可能计费的短信，6 位验证码在 5 分钟内有效。</p>
      <div class="fields">
        ${template('验证码模板编码', 'verify_template', s.verify_template)}
        ${check('开启建档手机号验证', 'verify_project', s.verify_project)}
      </div>
      <details><summary>查看验证码模板申请示例</summary>
        <p>在阿里云选择「验证码」类型，变量名为 code，长度为 6 位。</p>
        <p class="smsExample">${esc(verificationExample)}</p>
      </details>
    </fieldset>
    <fieldset>
      <legend>送达回执与手机回复</legend>
      <p>在阿里云「通用设置 → 回执配置」选择轻量消息队列，分别填入本系统专用的队列名。</p>
      <div class="fields">
        ${textInput('送达回执 · SmsReport', 'report_queue', s.report_queue, 'Alicom-Queue-…-SmsReport', 256)}
        ${textInput('手机回复 · SmsUp', 'up_queue', s.up_queue, 'Alicom-Queue-…-SmsUp', 256)}
      </div>
      ${check('接收已填写队列的消息', 'receive', s.receive)}
    </fieldset>
    <fieldset>
      <legend>业务通知</legend>
      <p>${esc(templateHint)} 留空的类型会跳过，站内消息正常保留。</p>
      <div class="fields">${Object.entries(s.labels).filter(([key]) => key !== 'trial')
        .map(([k, label]) => template(label, 'template_' + k, s.templates[k])).join('')}</div>
      ${check('自动向相关负责人发送已配置的业务通知', 'automatic', s.automatic)}
      <p>请在「单位与人员」核实联系手机号。发送验证码、试发和业务通知均可能产生短信费用。</p>
      <div class="smsConsent" hidden>
        ${check('已核实收件人，同意按阿里云计费规则自动发送', 'confirm_automatic', false)}
      </div>
    </fieldset>
    <fieldset>
      <legend>单号试发</legend>
      <p>可使用已配置的通知模板，或填写一份不含变量的通知模板。试发不会创建项目或工单。</p>
      ${template('专用试发模板编码（选填）', 'template_trial', s.templates.trial)}
      <div class="split wrap">
        <button type="button" data-trial-sms>${icon('send', 16)}试发短信</button>
        <button type="submit" class="primary">保存设置</button>
      </div>
    </fieldset>
  </form>`
}

export async function trialDialog(active, showSent, saved) {
  const s = saved || await api(settingsUrl)
  if (!active()) return
  const options = ['trial', ...Object.keys(s.labels).filter(k => k !== 'trial')].filter(k => s.templates[k])
  if (!s.credentials || !s.sign || !options.length) throw Error('请先在短信设置中保存密钥、签名和至少一个通知模板。')
  const token = crypto.randomUUID().replaceAll('-', '')
  const d = dialog('试发短信',
    phoneInput() + select('短信模板', 'event', options.map(k => opt(k, s.labels[k] + ' · ' + s.templates[k])).join('')) +
    '<p class="note" data-preview></p>' +
    '<label class="check"><input type="checkbox" name="confirmed" required>我已获该号码授权，同意发送一条可能计费的真实短信。</label>',
    async v => {
      const result = await api(url + '/test', {
        version: s.version, event: v.event, request_id: token, phone: v.phone, confirmed: !!v.confirmed,
      })
      if (active()) showSent(result)
    }, '确认试发')
  const choice = $('[name=event]', d)
  choice.onchange = () => {
    const sample = choice.value === 'trial' ? '使用无变量模板。' : '项目名使用“短信联调演示项目”。' +
      (choice.value === 'project' ? '' : '编号与数量均使用 1。')
    $('[data-preview]', d).textContent = `签名「${s.sign}」。${sample}请只发给本人或已同意测试的号码。`
  }
  choice.onchange()
}

export async function smsSettings(root, active, showSent) {
  root.innerHTML = loading
  function draw(s, saved = false) {
    if (!active()) return
    if (s.verify_provider === 'pnvs') return numberSettings(root, active, s, saved)
    root.innerHTML = settingsForm(s)
    const form = $('.smsForm', root)
    const f = form.elements
    const hint = $('.smsFeedback', form)
    const reports = $('.smsChecks', form)
    const inspect = $('[data-check-sms]', form)
    const trial = $('[data-trial-sms]', form)
    const consent = $('.smsConsent', form)
    const same = () => active() && form.isConnected
    function sync(dirty) {
      const forget = f.forget?.checked
      if (forget) {
        f.key_id.value = f.secret.value = ''
        f.verify_project.checked = f.receive.checked = f.automatic.checked = false
      }
      for (const name of ['key_id', 'secret', 'automatic', 'receive', 'verify_project']) f[name].disabled = !!forget
      consent.hidden = !f.automatic.checked
      f.confirm_automatic.required = !consent.hidden
      if (consent.hidden) f.confirm_automatic.checked = false
      inspect.disabled = dirty || !s.credentials || !(s.sign || s.report_queue || s.up_queue)
      trial.disabled = dirty || !s.credentials || !s.sign || !Object.values(s.templates).some(Boolean)
      hint.textContent = dirty ? '有更改尚未保存。保存后可检查配置。' : saved ?
        '设置已保存并在本机生效。' : s.version === 'unreadable' ?
        '本机配置无法解密，收发已暂停。请核对运行工作台的 Windows 账号。' :
        `建档验证${s.verify_project ? '已开启' : '未开启'} · 自动通知${s.automatic ? '已开启' : '未开启'} · 消息接收${s.receive ? '已开启' : '未开启'}`
      if (dirty) reports.replaceChildren()
    }
    sync(false)
    form.oninput = () => sync(true)
    form.onsubmit = async event => {
      event.preventDefault()
      if (form.inert) return
      const data = Object.fromEntries(new FormData(form))
      const templates = Object.fromEntries(Object.keys(s.labels).map(k => [k, data['template_' + k]?.trim() || '']))
      form.inert = true
      hint.textContent = '正在保存…'
      try {
        const updated = await api(settingsUrl, {
          version: s.version, key_id: data.key_id || '', secret: data.secret || '', sign: data.sign,
          forget: !!data.forget, automatic: !!data.automatic, confirm_automatic: !!data.confirm_automatic,
          verify_project: !!data.verify_project, verify_template: data.verify_template,
          receive: !!data.receive, up_queue: data.up_queue, report_queue: data.report_queue, templates,
        }, 'PUT')
        if (!same()) return
        draw(updated, true)
        root.scrollIntoView({ block: 'start' })
      } catch (error) {
        if (same()) {
          hint.textContent = '未保存'
          message(error.message, form)
        }
      } finally {
        form.inert = false
      }
    }
    inspect.onclick = async () => {
      form.inert = true
      reports.textContent = '正在核对已保存的配置，不会发送短信…'
      try {
        const { checks } = await api(url + '/check', { version: s.version })
        if (same()) reports.innerHTML = checks.map(item =>
          `<p class="${item.ok ? 'green' : 'red'}">${icon(item.ok ? 'circle-check' : 'circle-alert', 16)}
            <span>${esc(item.label)} · ${esc(item.message)}</span></p>`).join('') +
          '<p>检查不包含运营商实际送达测试。</p>'
      } catch (error) {
        if (same()) reports.textContent = error.message
      } finally {
        form.inert = false
      }
    }
    trial.onclick = () => busy(trial, () => trialDialog(same, showSent, s))
  }
  try {
    draw(await api(settingsUrl))
  } catch (error) {
    if (!active()) return
    root.innerHTML = empty('无法读取短信设置', error.message, '<button type="button">重试</button>', 'circle-alert')
    $('button', root).onclick = () => smsSettings(root, active, showSent)
  }
}
