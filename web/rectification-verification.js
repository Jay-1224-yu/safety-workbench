import { esc, icon, date } from './base.js'
import { evidencePhoto } from './inspections.js'
import { modelName } from './models.js'

const aiLabels = { pass: '已消除', fail: '未消除', uncertain: '存疑' }
const legacyLabels = { pass: '通过', fail: '未通过', uncertain: '需人工核实' }

function confidenceText(report) {
  if (report.method === 'identical_image') return '照片相同 · 置信度 100%'
  const score = report.model_confidence ?? report.confidence
  return Number.isFinite(score) ? `模型置信度 ${Math.round(score * 100)}%` : '置信度暂不可用'
}

function verificationSource(entry) {
  const report = entry.verification
  const source = report.model_used ? '复核模型：' + esc(modelName(entry.recheck_model)) : '本地照片校验 · 未调用模型'
  if (report.method === 'identical_image') return source + ' · 前后照片相同'
  if (report.alignment?.status !== 'matched') return source + ' · 无法确认同一位置'
  return source + (report.same_location === false ? ' · 画面已对齐，目标位置待核实' : ' · 画面已对齐')
}

export function verificationLabel(entry) {
  const result = entry.result || entry.review_result
  if (!result) return ''
  const tone = result === 'pass' ? 'green' : result === 'fail' ? 'red' : 'amber'
  const label = entry.verification ? aiLabels[result] : '历史复核 · ' + legacyLabels[result]
  return `<strong class="rectVerificationLabel ${tone}">${icon(result === 'pass' ? 'circle-check' : 'triangle-alert', 18)}${esc(label)}</strong>`
}

export function verificationSummary(entry) {
  if (!entry?.result || !entry.verification) return ''
  return `<section class="panel padded rectVerificationSummary" aria-label="本轮整改证据结论">
    <div class="split wrap"><div class="row wrap">${verificationLabel(entry)}
      <span class="rectConfidence">${confidenceText(entry.verification)}</span><span class="muted">第 ${entry.round_no} 轮整改</span></div>
      <button type="button" class="link" data-action="reviewEvidence">核对前后证据</button></div>
    <p class="rectStepNote">${esc(entry.reason)}</p>
    <p class="muted">${verificationSource(entry)}</p>
  </section>`
}

export function verificationView(entry, evidenceUrl) {
  const result = entry.result || entry.review_result
  if (!result) return '<p class="muted">正在校验本轮整改证据，请稍后刷新。</p>'
  const report = entry.verification
  const reason = entry.reason || entry.review_reason
  const matched = report?.alignment?.status === 'matched'
  const identical = report?.method === 'identical_image'
  const located = report?.evidence?.length && report.evidence_validated !== false
  return `<section class="rectVerification" tabindex="-1" aria-label="整改证据复核">
    <div class="row wrap rectVerificationResult">
      ${verificationLabel(entry)}
      ${report ? `<span class="rectConfidence">${confidenceText(report)}</span>` : ''}
      ${entry.rechecked_at ? `<time class="muted" datetime="${esc(entry.rechecked_at)}">${date(entry.rechecked_at)}</time>` : ''}
    </div>
    ${reason ? `<p class="rectStepNote">${esc(reason)}</p>` : ''}
    ${report ? `<p class="muted">${verificationSource(entry)}</p>`
      : '<p class="muted">历史记录未保存置信度、配准及证据框，请核对原始照片。</p>'}
    ${report?.hashes && evidenceUrl ? `<div class="rectComparison">
      ${evidencePhoto(evidenceUrl('before_marked'), report.target_box ? '巡检原图 · 隐患位置' : '巡检原图')}
      ${evidencePhoto(evidenceUrl('after_marked'), identical ? '整改照片 · 与原图相同' : located ? '整改照片 · 对应部位' : '整改照片 · 位置待核实')}
    </div>
    ${matched || identical ? `<details class="rectDifference"><summary>查看同位置差异${report.difference ? ' · 变化区域 ' + (report.difference.changed_ratio * 100).toFixed(1) + '%' : ''}</summary>
      <p class="muted">${identical ? '两张照片的像素完全相同。' : '橙色斜纹标出共同视野内的变化，光照和人员走动也可能造成差异。'}${report.target_box ? '红框标出原隐患位置。' : ''}</p>
      ${evidencePhoto(evidenceUrl('difference'), '同位置差异图')}
    </details>` : ''}` : ''}
    ${located && !identical ? `<ol class="rectEvidenceFindings" aria-label="证据说明">${report.evidence.map(e => `<li>${esc(e.finding)}</li>`).join('')}</ol>` : ''}
    ${report?.model_used ? '<small class="muted">置信度是模型对原始判断的自评分数，审核时请核对现场证据。</small>' : ''}
  </section>`
}
