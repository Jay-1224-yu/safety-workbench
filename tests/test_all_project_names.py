"""Additional authenticated all-page name checks used by the full role matrix."""
import csv
import io
import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient
import backend.api.ai as ai
import main
from backend.platform.workflow_access import transaction


def capture_all_project_pages(case, accounts, exported, project_name):
    p = case.p
    # Capture at a local address so console endpoints enforce their actual local-access boundary.
    with patch.dict(os.environ, INSPECTION_WORKER='0'), TestClient(main.app, base_url='http://127.0.0.1', client=('127.0.0.1', 8099)) as client:
        old_hazards = case.model.return_value.hazards
        case.model.return_value.hazards = old_hazards[:1]
        batches = {}
        for role in exported['roles']:
            cap = lambda name: name in role['user']['permissions']['global'] or name in role['user']['permissions']['projects'].get(p, [])
            if cap('inspect'):
                url, _ = case.run_task({'project_ids': [p]}, case.headers(accounts[role['key']]), legacy=False)
                batches[role['key']] = url
        case.model.return_value.hazards = old_hazards
        rule = case.call('POST', '/inspection/configs', data={'config_name': '名称全页面抽检', 'project_count': 2, 'exclude_recent_days': 0}, status=201)
        random_url, _ = case.run_task(rule)
        with transaction(ai.task_queue) as cur:
            cur.execute("INSERT INTO equipment(id,equipment_id,project_id,equipment_url,equipment_status) VALUES(%s,%s,%s,'rtsp://camera.invalid/name-audit','在线')", (int(case.prefix[:7],16), case.prefix+'CAM',p))
            cur.execute('UPDATE inspection_task SET project_name=project_id WHERE project_id=%s', (p,))
        exports = {r['key']: r for r in exported['roles']}
        for key, account in accounts.items():
            role = exports[key]
            headers = case.headers(account)
            access = role['user']['permissions']
            cap = lambda name: name in access['global'] or name in access['projects'].get(p, [])
            me = case.call('GET','/users/me',headers)
            case.assertTrue(all(m['project_name']==project_name for m in me['roles'] if m['project_id']==p), key)
            role['user']['roles'] = me['roles']
            responses = role['responses']
            def capture(path, url=None):
                response=client.get(url or path,headers=headers)
                case.assertIn(response.status_code,(200,403,404),(key,path,response.text[:200]))
                body=response.json()
                responses[path]={'status':response.status_code,'body':body}
                return response.status_code,body
            if key == 'platform_admin':
                case.assertEqual(capture('/projects')[0],403)
                code,devices=capture('/operations/devices',f'/operations/devices?q={project_name}')
                case.assertEqual(code,200)
                case.assertTrue(any(d['project_id']==p and d['project_name']==project_name for d in devices['items']))
                for path in ('/organizations','/auth/requests','/users'):
                    case.assertEqual(capture(path)[0],200)
                continue
            code,projects=capture('/projects')
            case.assertEqual(code,200)
            own=[r for r in projects if r['project_id']==p]
            case.assertTrue(all(r['project_name']==project_name for r in own),key)
            responses['/projects']['body']=own
            for suffix in ('equipment','members','onboarding'):
                capture(f'/projects/{p}/{suffix}')
            code,users=capture('/users')
            if code==200:
                case.assertTrue(all(a['project_name']==project_name for u in users for a in u['assignments'] if a['project_id']==p),key)
                # Keep the UI fixture limited to accounts associated with this test's project.
                responses['/users']['body']=[u for u in users if u['id'] in {a['user_id'] for a in accounts.values()}]
            code,options=capture('/users/assignment-options')
            if code==200:
                case.assertTrue(all(o['project_name']==project_name for o in options if o['project_id']==p),key)
                responses['/users/assignment-options']['body']=[o for o in options if o['project_id']==p]
            for kind in ('logs','opinions'):
                if cap(kind):
                    body={'kind':kind,'content':'完整项目名称关联流程验证'}
                    r=client.post(f'/projects/{p}/notes',json=body,headers=headers)
                    case.assertEqual(r.status_code,201,(key,r.text))
                code,notes=capture('/project-notes?kind='+kind,f'/project-notes?kind={kind}&project_id={p}')
                case.assertEqual(code,200 if cap(kind) else 403,(key,kind))
                if code==200:
                    case.assertTrue(notes['items'],key)
                    case.assertTrue(all(r['project_name']==project_name for r in notes['items']),key)
            if cap('network'):
                created=client.post('/inspection/schedules',headers=headers,json={'name':'项目名称巡检计划','project_ids':[p],'frequency':'once','run_at':'2099-01-01T08:00:00+08:00'})
                case.assertEqual(created.status_code,201,(key,created.text))
                sid=created.json()['id']
                case.assertEqual(client.patch(f'/inspection/schedules/{sid}',headers=headers,json={'enabled':False}).status_code,200)
            code,plans=capture('/inspection/schedules')
            case.assertEqual(code,200 if cap('network') else 403,(key,'network plans'))
            if code==200:
                own_plans=[r for r in plans if r['project_ids']==[p]]
                case.assertTrue(own_plans,key)
                case.assertTrue(all(r['projects'][0]['project_name']==project_name for r in own_plans),key)
                responses['/inspection/schedules']['body']=own_plans
            capture('/inspection/schedules/projects')
            for mode in ('active','random','network','all'):
                code,data=capture('/inspection/tasks?mode='+mode, f'/inspection/tasks?mode={mode}&days=0&q={project_name}')
                allowed=cap('tasks') and (mode not in ('random','network') or cap(mode))
                case.assertEqual(code,200 if allowed else 403,(key,mode))
                if code==200:
                    case.assertTrue(all(r['project_name']==project_name for r in data['items']), (key,mode))
                    if mode=='active' and key in batches:
                        case.assertTrue(data['items'],(key,'search by renamed project'))
                    for row in data['items']:
                        case.assertTrue(all(loc['project_name']==project_name for loc in row['locations'] if loc['project_id']==p),key)
                    # Deletion selection uses the same current display names.
                    delete=client.get(f'/inspection/tasks?mode={mode}&days=0&q={project_name}&deletable=true',headers=headers)
                    case.assertEqual(delete.status_code,200)
                    case.assertTrue(all(r['project_name']==project_name for r in delete.json()['items']),key)
                    responses['/inspection/tasks?mode='+mode+'&deletable=true']={'status':200,'body':delete.json()}
            if key in batches:
                url=batches[key]
                code,task=capture(url)
                case.assertEqual(code,200)
                case.assertTrue(all(r['project_name']==project_name for r in task['projects']),key)
                case.assertTrue(all(r['project_name']==project_name for r in task['details']),key)
                code,raw=capture(url+'/rectification-list')
                case.assertEqual(code,200)
                case.assertTrue(raw['items'],key)
                case.assertTrue(all(r['project_name']==project_name for r in raw['items']),key)
                csv_response=client.get(url+'/rectification-list?format=csv',headers=headers)
                case.assertEqual(csv_response.status_code,200)
                csv_rows=list(csv.DictReader(io.StringIO(csv_response.content.decode('utf-8-sig'))))
                case.assertTrue(all(r['项目']==project_name and r['项目编号']==p for r in csv_rows),key)
                role['task_url']=url
            code,data=capture('/data-overview',f'/data-overview?period=all&q={p}')
            if code==200:
                case.assertTrue(all(r['project_name']==project_name for r in data['projects']),key)
                if own:case.assertTrue(data['projects'],key)
                for row in data['orders']+data['device_alerts']:
                    case.assertEqual(row['project_name'],project_name,key)
                download=client.get(f'/data-overview/export?view=risks&period=all&q={p}',headers=headers)
                case.assertEqual(download.status_code,200)
                if own:case.assertIn(project_name,download.text,key)
            # Open management dialogs with real authorized responses, never credentials.
            if key in ('platform_admin','bureau_primary'):
                capture('/organizations')
                capture('/auth/requests')
            print(f'ALL PAGES {key}: account roles, projects/devices, tasks/details/raw/CSV, schedules, personnel/assignment, notes, overview/export checked',flush=True)
        with transaction(ai.task_queue) as cur:
            cur.execute('UPDATE equipment SET equipment_status=%s WHERE equipment_id=%s',('停用',case.prefix+'CAM'))
        # Project names on saved schedules must survive the loss of eligible cameras.
        for key in ('bureau_primary','construction_primary','safety'):
            response=client.get('/inspection/schedules',headers=case.headers(accounts[key]))
            case.assertEqual(response.status_code,200)
            rows=[r for r in response.json() if r['project_ids']==[p]]
            case.assertTrue(all(r['projects'][0]['project_name']==project_name for r in rows),key)
            exports[key]['responses']['/inspection/schedules']['body']=rows
            candidates=client.get('/inspection/schedules/projects',headers=case.headers(accounts[key]))
            exports[key]['responses']['/inspection/schedules/projects']={'status':candidates.status_code,'body':candidates.json()}
