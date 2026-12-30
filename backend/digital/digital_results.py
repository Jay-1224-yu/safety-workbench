"""从已授权、已刷新项目名称的本地记录构造同一份展示、复制和导出正文。"""
from collections import defaultdict
import re


def _prose(paragraphs):
    """同一对象内合并重复句，保留全部来源，绝不跨工单合并。"""
    seen, lines, sources = set(), [], []
    for p in paragraphs:
        for sentence in re.split(r'(?<=[。！？])|\n', p['text']):
            sentence = sentence.strip()
            key = re.sub(r'[\s。！？]+', '', sentence)
            if key and key not in seen:
                lines.append(sentence)
                seen.add(key)
        if p['source'] not in sources:
            sources.append(p['source'])
    return ''.join(lines), sources


def _explanation(items, analysis):
    """只在缺少相应讲解时使用本地核对要点，包括未送给模型的私有材料。"""
    by_source = defaultdict(list)
    cited = set()
    for paragraph in analysis:
        by_source[paragraph['source']].append(paragraph)
        cited.add(paragraph.get('reference', {}).get('item_index'))
    answers = defaultdict(list)
    for source, paragraphs in by_source.items():
        text, _ = _prose(paragraphs)
        answers[text].append(source)
    checks = []
    for i, item in enumerate(items):
        if i in cited:
            continue
        check = item.get('check') or item['text'].split('\n条文原文：')[0]
        check = re.sub(r'^(作业前请核对|请组织核查|请现场复验)：', '', check).strip()
        if check and not any(check.rstrip('。') in text for text in answers):
            checks.append(check)
    return answers, '\n'.join(dict.fromkeys(checks))


def _legacy_details(item):
    """旧台账无结构化明细。无法完整识别时原样保留本地结果。"""
    rows = []
    for line in item['text'].splitlines():
        match = re.fullmatch(r'(明细 #\d+)　(.+风险）)。(.*)', line)
        if not match:
            return []
        label, subject, note = match.groups()
        note = note.strip()
        rows.append(dict(label=label, subject=label+'　'+subject, outcome=note.split('，', 1)[0],
                         reused='复用巡检原图' in note,
                         missing=note.removeprefix('待补核：').split('、') if note.startswith('待补核：') else []))
    return rows


def _review(item, advice):
    rows = item.get('details') or _legacy_details(item)
    for row in rows:
        action, refs = _prose(advice[row['label']])
        outcome = row['outcome']
        if row['reused']:
            if ('原图' not in action or not re.search('补拍|重拍|重新拍', action)
                    or re.search('建议复用|请复用|建议使用巡检原图', action)):
                action, refs = '整改照片复用巡检原图，请补拍同位置照片后重新提交。', []
        else:
            # 旧回复有时先复述“初判显示已整改”，保留本地初判和后面的核查动作。
            result = outcome.removeprefix('初判')
            action = re.sub(r'^(?:本轮|该条|当前)?(?:AI\s*)?初判(?:显示|为|结果为)?' +
                            re.escape(result) + r'[，。；\s]*', '', action)
            if outcome not in action:
                action = outcome + '。' + action
        yield row['subject'] + '。' + action, refs


def _materials(item, advice):
    groups = defaultdict(list)
    for row in item.get('details') or _legacy_details(item):
        groups[tuple(row['missing'])].append(row['label'])
    for missing, labels in groups.items():
        # 同一工单内缺项完全一致的明细共用一个补核方法。
        paragraphs = [p for label in labels for p in advice[label]]
        action, refs = _prose(paragraphs)
        remaining = [name for name in missing if name not in action]
        if remaining and len(remaining) < len(missing):
            action = action.rstrip('。') + '。另请补核' + '、'.join(remaining) + '。'
        elif remaining:
            action = '待补核：' + '、'.join(remaining) + '。' + action
        elif not missing and not re.search('均有记录|齐全|均已登记', action):
            action = '四项材料均有登记。' + action
        yield '、'.join(labels) + '　' + action, refs


def _reminder(item, paragraphs):
    # 旧记录可能按明细返回多份相同用途的话术，整组仅选用一份。
    action, refs = _prose(paragraphs[:1])
    action = re.sub(r'^(?:您好|你好)[，！。 ]*', '', action)
    action = re.sub(r'^(?:该事项|本单|工单|本事项)?(?:已逾期|即将到期)[，。！ ]*', '', action)
    meta = item.get('reminder')
    if not meta:
        first = item['text'].partition('\n')[0]
        prefix, sep, _ = first.partition('（')
        return (prefix + '。' + action if sep and action and '截止时间' in prefix else first), refs
    if not action:
        action = meta['advice']
    elif '逾期' in item['title'] and not re.search('预计|完成时间|完成日期|何时', action):
        action = action.rstrip('。') + '，并说明预计完成时间。'
    return f"{meta['person']}，本单有 {len(item['details'])} 项待处理，截止时间为 {meta['deadline']}。" + action, refs


def _candidates(item, advice):
    choices = item.get('choices')
    if not choices:
        choices = []
        for line in item['text'].splitlines():
            match = re.fullmatch(r'(.+)（人员 #(\d+)） · (.+)', line)
            if match:
                name, staff, reasons = match.groups()
                choices.append(dict(label='候选人 #'+staff, name=name,
                                    reasons=[] if reasons.startswith('仅岗位符合') else reasons.split('、')))
    for person in choices:
        action, refs = _prose(advice[person['label']])
        reasons = person['reasons'] or ['仅岗位符合']
        facts = '、'.join(reason for reason in reasons if not re.search(
            re.escape(reason.removesuffix('匹配')) + r'(?:与任务|与作业区域|已|相)?匹配', action))
        if not action and not person['reasons']:
            action = '请核实工种和当班区域。'
        yield f"{person['name']}（{person['label']}）　" + (facts+'。' if facts else '') + action, refs


def compose(code, data):
    """每个段落携带原始来源序号。未被模型覆盖的行仍展示本地结果。"""
    blocks = []

    def add(text, sources=(), heading=''):
        if text:
            blocks.append(dict(heading=heading, text=text, sources=list(sources)))

    items = data['items']
    analysis = data.get('analysis', [])
    if code == 'DE-06':
        add(data['summary'])
        if analysis:
            add(*_prose(analysis))
        else:
            add('　'.join(i['title']+' '+i['text'] for i in items if not i.get('task_id')))
        return blocks
    if not items:
        add(data['summary'])
        return blocks
    if code == 'DE-07' and data.get('mode') == 'project_overview':
        for item in items:
            add(item['text'], heading=item.get('title', '项目概况'))
        return blocks
    if code == 'DE-07':
        answers, checks = _explanation(items, analysis)
        if any(item.get('plain_explanation') for item in items):
            # Retain the validated advice and its source indices alongside the local three-layer view.
            for text, sources in answers.items():
                add(text, sources, heading='核对建议')
            for item in items:
                add(item.get('plain_explanation', ''), heading='白话说明')
                add(item.get('check_text') or item.get('check', ''), heading='现场检查')
                add(item.get('original_text', ''), heading='规范原文')
        else:
            for text, sources in answers.items():
                add(text, sources)
            add(checks, heading='现场核对要点')
        return blocks

    if code == 'DE-01':
        add(data['summary'])
    elif code == 'DE-05':
        tied = len(items[0].get('choices', [])) > 1 or '多人并列' in items[0]['text']
        add(items[0]['title']+'。' + ('多人并列，请人工选择。' if tied else ''))
    else:
        if code == 'DE-03':
            add(data['summary'].replace('仅核对登记情况，不判断材料真实性。', ''))
        else:
            add(data['summary'].split('。', 1)[0] + '。' + ('仅为草稿，未发送通知。' if code == 'DE-04' else ''))

    grouped = defaultdict(list)
    for p in analysis:
        index = p.get('reference', {}).get('item_index')
        if index is not None:
            grouped[index].append(p)
    for index, item in enumerate(items):
        paragraphs = grouped[index]
        title = item['title']
        if code == 'DE-01':
            title = '风险分 ' + title.replace(' 分 · ', ' · ', 1)
        # 单项目在顶端展示一次，多项目仍保留每组所属项目。身份始终由本地索引关联。
        heading = ' · '.join(filter(None, (None if data.get('project_name') else item.get('project_name'), title)))
        if code == 'DE-01':
            valid = [p for p in paragraphs if not re.search('扣分|扣除|减分|失分', p['text'])]
            action, refs = _prose(valid)
            equipment = item.get('equipment') or item['text'].partition('。建议点位：')[2]
            text = ('建议点位：' + equipment + '。\n' + action) if equipment and action else item['text']
            add(text, refs, heading)
        elif code == 'DE-04':
            add(*_reminder(item, paragraphs), heading=heading)
        else:
            advice = defaultdict(list)
            for p in paragraphs:
                advice[p['reference'].get('detail')].append(p)
            render = {'DE-02': _review, 'DE-03': _materials, 'DE-05': _candidates}[code]
            lines = list(render(item, advice))
            for i, (text, refs) in enumerate(lines):
                add(text, refs, heading if i == 0 and code != 'DE-05' else '')
            if not lines:
                add(item['text'], heading=heading)
    return blocks


def plain(blocks, project_name=None):
    return '\n\n'.join(filter(None, [project_name] + [
        '\n'.join(filter(None, (b['heading'], b['text']))) for b in blocks
    ]))
