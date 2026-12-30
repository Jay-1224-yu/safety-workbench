import {
  $,
  api,
  checkPassword,
  creditInput,
  esc,
  field,
  icon,
  opt,
  orgTypes,
  passwords,
  phoneInput,
  select,
  submit,
} from './base.js'

const params = new URLSearchParams(location.search)
const returnFragment = () => params.get('next') ?? location.hash
const destination = () => {
  const fragment = returnFragment()
  return fragment.startsWith('#') ? '/workbench' + fragment : '/workbench'
}
const registering = location.pathname === '/register'
const usingToken = !registering && params.get('method') === 'token'
const activating = !registering && params.get('method') === 'activate'
const pageTitle = activating ? '激活账号' : registering ? '注册' : usingToken ? '令牌登录' : '登录'
const title = $('#account-title')
const note = $('#account-note')
const content = $('#account-body')

function accountURL(page, method) {
  const previous = returnFragment()
  const query = new URLSearchParams()
  if (previous.startsWith('#')) query.set('next', previous)
  if (method) query.set('method', method)
  const suffix = query.toString()
  return suffix ? page + '?' + suffix : page
}

document.title = pageTitle + ' · 安全监管'
title.textContent = pageTitle

async function enterExistingSession() {
  if (registering || activating || !sessionStorage.getItem('auth')) return false
  try {
    await api('/users/me')
  } catch {
    return false
  }
  location.replace(destination())
  return true
}

const username = field(
  '用户名',
  'username',
  '',
  'required maxlength="255" autocomplete="username" placeholder="请输入用户名"',
)

const loginFields =
  username +
  field(
    '密码',
    'password',
    '',
    'required maxlength="128" autocomplete="current-password" placeholder="请输入密码"',
    'password',
  )
const activationFields = username +
  field('一次性激活码', 'code', '', 'required autocomplete="off" minlength="20" maxlength="128"', 'password') +
  passwords()
const tokenFields = field(
  '个人访问令牌',
  'token',
  '',
  'required autocomplete="off" placeholder="粘贴访问令牌"',
  'password',
)
const registrationFields =
  field(
    '单位名称',
    'org_name',
    '',
    'required maxlength="255" autocomplete="organization" placeholder="请输入证照上的单位全称"',
  ) +
  '<div class="fields">' +
  select('角色类型', 'org_type', orgTypes.map((type) => opt(type, type)).join('')) +
  creditInput() +
  '</div><div class="fields">' +
  field('姓名', 'real_name', '', 'required maxlength="50" autocomplete="name"') +
  phoneInput() +
  '</div>' +
  username +
  '<div class="fields">' +
  passwords() +
  '</div>'

function renderAccount() {
  const loginURL = accountURL('/login')
  const registerURL = accountURL('/register')
  const tokenURL = accountURL('/login', 'token')
  if (registering || usingToken || activating) {
    const back = $('.account-back')
    back.href = loginURL
    back.hidden = false
    back.innerHTML = icon('arrow-left', 17) + '返回登录'
  }
  if (registering) {
    note.textContent = '每个单位限注册一个账号。提交后由平台管理员审核。'
    note.hidden = false
  }
  if (activating) {
    note.textContent = '输入管理员单独交付的激活码。激活码 24 小时内有效，只能使用一次。'
    note.hidden = false
  }
  const alternateMethod = usingToken
    ? `<a href="${esc(loginURL)}">密码登录</a>`
    : `<a href="${esc(tokenURL)}">令牌登录</a>`
  content.innerHTML = `<form method="post" class="account-form">
  ${registering ? registrationFields : activating ? activationFields : usingToken ? tokenFields : loginFields}
  <p class="notice red" role="alert" tabindex="-1" hidden></p>
  ${submit(registering ? '提交注册申请' : activating ? '激活并设置密码' : '登录')}
</form>
<div class="account-links">
  <p>${registering || activating ? `已有账号？<a href="${esc(loginURL)}">登录</a>` : `没有账号？<a href="${esc(registerURL)}">注册</a>`}</p>
  ${registering || activating ? '' : alternateMethod}
  ${registering || activating ? '' : '<a href="' + esc(accountURL('/login', 'activate')) + '">首次激活</a>'}
</div>`

  const form = $('.account-form')
  const error = $('.notice', form)
  form.addEventListener('submit', async (event) => {
    event.preventDefault()
    const button = $('button[type=submit]', form)
    if (button.disabled) return
    const values = Object.fromEntries(new FormData(form))
    error.hidden = true
    button.disabled = true
    button.setAttribute('aria-busy', 'true')
    try {
      if (registering) {
        checkPassword(values)
        delete values.confirm
        const result = await api('/auth/register', values, 'POST', null)
        title.textContent = '注册申请已提交'
        document.title = title.textContent + ' · 安全监管'
        note.hidden = true
        content.innerHTML = `<p class="account-success">申请编号 <strong>#${esc(result.request_id)}</strong>。审核通过后即可使用用户名和密码登录。</p>
        <a class="button primary" href="${esc(loginURL)}">返回登录</a>`
        title.tabIndex = -1
        title.focus()
        return
      }
      if (activating) {
        checkPassword(values)
        delete values.confirm
        await api('/auth/activate', values, 'POST', null)
        title.textContent = '密码已设置'
        note.textContent = '请使用新密码登录。'
        content.innerHTML = '<a class="button primary" href="' + esc(loginURL) + '">返回登录</a>'
        $('a', content).focus()
        return
      }
      let token
      if (usingToken) {
        token = values.token.trim().replace(/^Bearer\s+/i, '')
        if (!/^[\x21-\x7E]+$/.test(token)) throw Error('请粘贴有效的个人访问令牌。')
        await api('/auth/token', {}, 'POST', token)
      } else {
        token = (await api('/auth/login', values, 'POST', null)).access_token
      }
      await api('/users/me', undefined, 'GET', token)
      sessionStorage.setItem('auth', token)
      location.replace(destination())
    } catch (cause) {
      error.textContent = cause.message
      error.hidden = false
      error.focus()
    } finally {
      button.disabled = false
      button.removeAttribute('aria-busy')
    }
  })
}

if (!(await enterExistingSession())) {
  renderAccount()
  window.addEventListener('hashchange', renderAccount)
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) enterExistingSession()
  })
}
