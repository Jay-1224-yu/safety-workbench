// Local gallery. It does not start an application session or read any database.
const scenes = {
  edge: {
    before: 'edge-before', after: 'edge-after', mark: '临边缺口',
    issue: '楼层临边防护中断', fact: '两段黄色护栏间存在缺口，横杆和踢脚板在这里中断。',
    correction: '缺口处已补装护栏', check: '图中出现连续的护栏、网片和踢脚板，连接强度仍需现场核实。',
    article: '第一条', quote: '楼层临边防护应连续。发现护栏中断、缺口或连接松动时，记录楼层、方位和相邻立柱，交由负责人现场核实。',
  },
  opening: {
    before: 'opening', after: 'opening-after', mark: '预留洞口',
    issue: '楼板预留洞口未见盖板', fact: '混凝土楼面上的洞口敞开，左侧木板没有覆盖洞口。',
    correction: '洞口处已加装盖板', check: '图中可见带有警示条纹的盖板，固定措施仍需现场核实。',
    article: '第二条', quote: '预留洞口的盖板和固定情况应逐项记录。视线受阻时，补拍近景，不从单张照片推断固定强度。',
  },
}
const checks = '复核时对照同一位置的整改前后照片，核实栏杆、网片与踢脚板的连续性，保留人工检查结论。'
const captions = {
  inspection: '对照现场画面和隐患位置，查看证据与引用原文。',
  knowledge: '按工地、类别和描述试查条款。清单只对指定项目生效。',
  assistant: '数字讲解员在授权内检索原文，给出通俗解释、检查要点和可追溯依据。',
  overview: '同一批次的两条隐患进入监管统计，项目和工单分别计数。',
  mobile: '手机布局将现场画面放在前面，便于一线人员逐项核对。',
}
const byId = id => document.getElementById(id)
function press(button) {
  for (const item of button.parentElement.querySelectorAll('button'))
    item.setAttribute('aria-pressed', String(item === button))
}
function update(mode) {
  const key = byId('point').value
  const data = scenes[key]
  const after = mode === 'after'
  byId('photo').src = 'demo/assets/' + (after ? data.after : data.before) + '.png'
  byId('photo').alt = after ? data.correction : data.issue
  const box = document.querySelector('.box')
  box.hidden = mode !== 'marked'
  box.classList.toggle('opening', key === 'opening')
  byId('mark').textContent = data.mark
  byId('status').textContent = after ? '整改反馈 · 待现场验收' : '高风险 · 待人工复核'
  byId('status').classList.toggle('review', after)
  byId('finding').textContent = after ? data.correction : data.issue
  byId('fact').textContent = after ? data.check : data.fact
  byId('section').textContent = '楼层防护巡检清单（演示） · ' + (after ? '第三条' : data.article)
  byId('quote').textContent = after ? checks : data.quote
}
byId('point').addEventListener('change', () => update(document.querySelector('[data-photo][aria-pressed=true]').dataset.photo))
for (const button of document.querySelectorAll('[data-photo]')) {
  button.addEventListener('click', () => { press(button); update(button.dataset.photo) })
}
for (const button of document.querySelectorAll('[data-shot]')) {
  button.addEventListener('click', () => {
    press(button)
    const key = button.dataset.shot
    byId('caption').textContent = captions[key]
    byId('screen').src = byId('large').href = 'docs/screenshots/' + key + '.png'
    byId('screen').alt = button.textContent
    byId('screen').classList.toggle('mobile', key === 'mobile')
  })
}
