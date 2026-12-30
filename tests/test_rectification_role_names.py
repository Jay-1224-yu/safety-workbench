"""整改名称和角色矩阵。仅在 inspection_test_* 库写入测试数据。"""
import json
import os
import unittest
from pathlib import Path
from typing import get_args

import backend.api.ai as ai
from backend.platform.role_permissions import ROLE_ORG, Role, WORKERS
from tests.test_workflow import Workflow, image_bytes
from backend.platform.workflow_access import issue, transaction
from backend.inspection.project_inspection import notify


class RectificationRoleNames(Workflow):
    def test_all_roles_show_project_names_and_respect_scope(self):
        project_name = '城北实验中学扩建及综合配套设施建设项目（模拟）'
        accounts = {'platform_admin': self.root_user}
        units = {'施工企业': (self.org, self.owner)}
        for unit, key in [('建设单位', 'owner_primary'), ('监理单位', 'supervision_primary'), ('住建局', 'bureau_primary')]:
            org = self.call('POST', '/organizations', data={'name': self.prefix + unit, 'org_type': unit}, status=201)['org_id']
            owner = self.call('POST', '/users', data={'username': self.prefix + key, 'real_name': unit + '主账号', 'org_id': org}, status=201)
            units[unit] = (org, owner)
            accounts[key] = owner
        accounts['construction_primary'] = self.owner
        for role in get_args(Role):
            unit = ROLE_ORG.get(role, '施工企业')
            if role in self.staff:
                account = self.staff[role]
            else:
                with transaction(ai.task_queue) as cur:
                    account = issue(cur, self.prefix + role, role, 2, units[unit][0])
                if role == 'regulator':
                    # Historical role is deliberately ignored by current permissions.
                    with transaction(ai.task_queue) as cur:
                        cur.execute('INSERT INTO project_member(project_id,user_id,role_code) VALUES(%s,%s,%s)', (self.p, account['user_id'], role))
                else:
                    self.call('PUT', f'/projects/{self.p}/members', data={'user_id': account['user_id'], 'role': role})
                self.staff[role] = account
            accounts[role] = account
        for unit, role in [('建设单位', 'owner_lead'), ('监理单位', 'chief_supervisor'), ('施工企业', 'contractor')]:
            self.call('PUT', f'/projects/{self.p}/members', data={'user_id': units[unit][1]['user_id'], 'role': role})
        for unit, key in [('建设单位', 'owner_dispatcher'), ('监理单位', 'supervision_dispatcher')]:
            with transaction(ai.task_queue) as cur:
                account = issue(cur, self.prefix + key, key, 2, units[unit][0])
            self.call('PUT', f'/projects/{self.p}/members', data={'user_id': account['user_id'], 'role': 'dispatcher'})
            accounts[key] = account
        with transaction(ai.task_queue) as cur:
            accounts['unassigned'] = issue(cur, self.prefix + 'unassigned', '未分配岗位人员', 2, self.org)
        outside_org = self.call('POST', '/organizations', data={'name': self.prefix + '外部施工企业', 'org_type': '施工企业'}, status=201)['org_id']
        with transaction(ai.task_queue) as cur:
            accounts['outside_unit'] = issue(cur, self.prefix + 'outside', '外部单位人员', 2, outside_org)

        self.model.return_value.hazards *= 12
        _, legacy = self.run_task({'project_ids': [self.p]})
        legacy_id = legacy['projects'][0]['list_id']
        base = f'/rectification-lists/{legacy_id}'
        remaining = iter(self.call('GET', base, 'dispatcher')['items'])
        worker_orders = {}
        def dispatch(person, creator='dispatcher'):
            item = next(remaining)
            return self.call('POST', base + '/orders', creator, {
                'responsible_id': self.staff[person]['user_id'], 'item_ids': [item['item_id']],
                'requirement': '名称及角色矩阵验证', 'deadline': '2099-01-01T10:00:00+08:00',
            }, 201)
        for role in WORKERS:
            worker_orders[role] = dispatch(role)
        for creator in ('manager', 'chief_supervisor', 'supervisor'):
            dispatch('worker', creator)
        review_details = {}
        for target in ('safety', 'manager', 'contractor', 'supervisor'):
            order = dispatch('worker')
            did = order['details'][0]['detail_id']
            url = f'/rectification-details/{did}'
            feedback = self.call('POST', url + '/feedback', 'worker', status=201,
                                 files={'after': ('after.png', image_bytes('blue'), 'image/png')}, data_form='矩阵测试整改')
            fid = feedback['feedback_id']
            self.call('POST', url + f'/recheck?feedback_id={fid}', 'worker')
            for stage in order['stages']:
                if stage == target:
                    break
                reviewer = 'chief_supervisor' if stage == 'supervisor' else stage
                self.call('POST', url + '/approve', reviewer, {'feedback_id': fid, 'node': stage, 'approved': True, 'opinion': '验证前序审核'})
            review_details[target] = did

        # Simulate a historical platform handoff using the same initial node as a bureau batch.
        lists = [legacy_id]
        for source, initiator in [('platform', self.admin), ('bureau', self.headers(accounts['bureau_primary'])),
                                  ('supervision', self.headers(accounts['chief_supervisor'])), ('construction', self.headers(accounts['worker']))]:
            _, status = self.run_task({'project_ids': [self.p]}, initiator, legacy=False, creator=self.admin if source == 'bureau' else None)
            lid = status['projects'][0]['list_id']
            if source == 'platform':
                with transaction(ai.task_queue) as cur:
                    cur.execute("UPDATE task SET rectification_route='platform',inspection_started_by=%s "
                                "WHERE task_id=%s", (self.root_user['user_id'], status['task_id']))
            lists.append(lid)
            operator = 'chief_supervisor' if source in ('platform', 'bureau') else 'safety'
            checklist = self.call('GET', f'/rectification-lists/{lid}', operator)
            ids = [checklist['items'][0]['item_id']]
            if source in ('platform', 'bureau'):
                self.call('POST', f'/rectification-lists/{lid}/orders', operator, {
                    'responsible_id': accounts['safety']['user_id'], 'item_ids': ids,
                    'requirement': '交接验证', 'deadline': '2099-01-01T10:00:00+08:00',
                }, 201)
            else:
                self.call('POST', f'/rectification-lists/{lid}/claim', operator, {'item_ids': ids}, 201)
        _, foreign = self.run_task({'project_ids': [self.q]})
        foreign_id = foreign['projects'][0]['list_id']

        with transaction(ai.task_queue) as cur:
            cur.execute('UPDATE inspection_task SET project_name=%s WHERE project_id=%s', ('12', self.p))
            cur.execute('UPDATE project SET project_name=%s WHERE project_id=%s', (project_name, self.p))
            for key, account in accounts.items():
                if key in WORKERS:
                    notify(cur, self.p, 'order', worker_orders[key]['order_id'], '矩阵测试工单通知', user=account['user_id'])
                elif key in review_details or key == 'chief_supervisor':
                    notify(cur, self.p, 'review', review_details.get(key, review_details['supervisor']), '矩阵测试审核通知', user=account['user_id'])
                else:
                    notify(cur, self.p, 'list', legacy_id, '矩阵测试清单通知', user=account['user_id'])

        exported = {'project_id': self.p, 'project_name': project_name, 'roles': []}
        for key, account in accounts.items():
            headers = self.headers(account)
            me = self.call('GET', '/users/me', headers)
            capability = lambda name: name in me['permissions']['global'] or name in me['permissions']['projects'].get(self.p, [])
            responses = {}
            def capture(url):
                response = self.client.get(url, headers=headers)
                self.assertIn(response.status_code, (200, 403, 404), (key, url, response.text[:200]))
                body = response.json()
                responses[url] = {'status': response.status_code, 'body': body}
                return response.status_code, body
            if key == 'platform_admin':
                for url in ('/rectification-lists', '/rectifications', '/rectification-flows', '/notifications',
                            f'/rectification-lists/{legacy_id}', f'/rectification-flows/{foreign_id}'):
                    self.assertEqual(capture(url)[0], 403)
                exported['roles'].append({'key': key, 'user': {k: me[k] for k in (
                    'id', 'real_name', 'account_level', 'role_type', 'roles', 'permissions')}, 'responses': responses})
                continue
            _, entries = capture('/rectification-lists')
            own_lists = [row for row in entries if row['project_id'] == self.p]
            self.assertEqual(bool(own_lists), capability('lists'), (key, 'list visibility'))
            self.assertTrue(all(row['project_name'] == project_name for row in own_lists), key)
            responses['/rectification-lists']['body'] = own_lists
            for lid in lists:
                code, body = capture(f'/rectification-lists/{lid}')
                if code == 200:
                    self.assertEqual(body['project_name'], project_name, key)
            for view in ('all', 'assigned', 'reviews', 'progress'):
                url = '/rectifications?view=' + view
                _, rows = capture(url)
                own = [r for r in rows if r['project_id'] == self.p]
                self.assertTrue(all(r['project_name'] == project_name for r in own), (key, view))
                if key != 'platform_admin':
                    self.assertFalse(any(r['project_id'] == self.q for r in rows), key)
                responses[url]['body'] = own
                if key in WORKERS and view == 'assigned':
                    self.assertTrue(own, (key, 'assigned work order is missing'))
                if key in ('manager', 'safety', 'contractor', 'chief_supervisor', 'supervisor') and view == 'reviews':
                    self.assertTrue(own, (key, 'pending review is missing'))
                for row in own:
                    code, detail = capture(f"/rectification-details/{row['detail_id']}")
                    self.assertEqual(code, 200, key)
                    self.assertEqual(detail['project_name'], project_name, key)
            _, flows = capture('/rectification-flows')
            own_flows = [r for r in flows['items'] if r['id'] in lists]
            self.assertTrue(all(r['project_name'] == project_name for r in own_flows), key)
            responses['/rectification-flows']['body']['items'] = own_flows
            for lid in lists:
                code, flow = capture(f'/rectification-flows/{lid}')
                if code == 200:
                    self.assertEqual(flow['project_name'], project_name, key)
            _, notes = capture('/notifications')
            own_notes = [n for n in notes if n['project_id'] == self.p]
            self.assertEqual(bool(own_notes), capability('inbox'), (key, 'notification visibility'))
            self.assertTrue(all(n['project_name'] == project_name for n in own_notes), key)
            responses['/notifications']['body'] = own_notes
            for url in (f'/rectification-lists/{foreign_id}', f'/rectification-flows/{foreign_id}'):
                status, _ = capture(url)
                if key not in ('platform_admin', 'bureau_primary'):
                    self.assertIn(status, (403, 404), (key, url))
            exported['roles'].append({'key': key, 'user': {k: me[k] for k in ('id', 'real_name', 'account_level', 'role_type', 'roles', 'permissions')}, 'responses': responses})
            print(f'ROLE {key}: list/list detail, orders/reviews/progress, workflow/detail, notifications and foreign scope checked', flush=True)

        from tests.test_all_project_names import capture_all_project_pages
        capture_all_project_pages(self, accounts, exported, project_name)

        # A historical list must retain its snapshot if the current archive lacks a name.
        with transaction(ai.task_queue) as cur:
            cur.execute('UPDATE project SET project_name=%s WHERE project_id=%s', ('   ', self.p))
            cur.execute('UPDATE inspection_task SET project_name=%s WHERE project_id=%s', ('历史完整项目名称', self.p))
        self.assertEqual(self.call('GET', base, 'dispatcher')['project_name'], '历史完整项目名称')
        with transaction(ai.task_queue) as cur:
            cur.execute('UPDATE project SET project_name=%s WHERE project_id=%s', (project_name, self.p))
        out = Path('.verification/rectification-role-name-fixtures.json')
        out.write_text(json.dumps(exported, ensure_ascii=False, default=str), encoding='utf-8')
        print(f'Exported sanitized API responses for {len(accounts)} role/account combinations (no tokens): {out}', flush=True)


def load_tests(loader, tests, pattern):
    # Reuse the workflow setup/helpers without rerunning inherited test cases on discovery.
    return unittest.TestSuite([RectificationRoleNames('test_all_roles_show_project_names_and_respect_scope')])
