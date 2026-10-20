"""No server/browser dependency: test that invalid evidence cannot produce an improvement."""
import copy
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from bench_frontend_ab import check_evidence
from frontend_ab_model import (
    checked_plan,
    compare_runs,
    digest,
    expected_targets,
    make_plan,
    plan_digest,
    response_digest,
)


class FrontendAbTest(unittest.TestCase):
    def test_equivalent_timestamp_spellings_share_response_hash(self):
        values=['2026-10-10T00:00:00Z','2026-10-10T00:00:00+00:00',
                '2026-10-10T09:00:00+09:00','2026-10-10T00:00:00.000000']
        self.assertEqual(len({response_digest({'nested':[{'published_at':s}]}) for s in values}),1)
        self.assertNotEqual(digest(values[0]),digest(values[1]))

    def test_response_hash_preserves_real_changes_and_plan_integrity(self):
        original={'stamp':'2026-10-10T00:00:00Z','text':'original','count':2}
        for changes in ({'stamp':'2026-10-10T00:00:01Z'},{'text':'changed'},
                        {'count':3},{'extra':None}):
            self.assertNotEqual(response_digest(original),response_digest({**original,**changes}))
        plan=self.plan();plan.pop('response_hash_version');plan['plan_sha256']=plan_digest(plan)
        with self.assertRaisesRegex(ValueError,'old response hash'):checked_plan(plan)

    def test_cold_plan_matches_warm_preflight_response(self):
        from unittest.mock import patch

        from bench_frontend_ab import resources
        home,pages=self.fixtures()
        home['updated_at']='2026-10-10T00:00:00Z'
        for page in pages.values():page['topic']['snapshot_at']='2026-10-10T00:00:00Z'
        plan=make_plan(home,pages,day='2026-09-20',backend_version='0.16.65',visits=4,timeline=10,users=4,seed=42,dwell=0)
        warm_home=copy.deepcopy(home);warm_home['updated_at']='2026-10-10T00:00:00+00:00'
        warm_pages=copy.deepcopy(pages)
        for page in warm_pages.values():page['topic']['snapshot_at']='2026-10-10T00:00:00+00:00'
        def get(url):
            if url.endswith('/health'):return {'version':'0.16.65'}
            if '/home?' in url:return warm_home
            return warm_pages[url.split('/topics/')[1].split('/')[0]]
        with patch('bench_frontend_ab.get_json',get):
            version,hashes=resources('http://127.0.0.1:8000',plan)
        self.assertEqual(version,plan['backend_version']);self.assertEqual(hashes,plan['resources'])
        self.assertEqual(plan,checked_plan(plan))

    def fixtures(self):
        root=Path(__file__).resolve().parents[1]/'frontend/public/fixtures'
        home=json.loads((root/'home.json').read_text(encoding='utf-8'))
        pages={str(i):json.loads((root/f'topic-{i}.json').read_text(encoding='utf-8')) for i in range(9001,9006)}
        return home,pages
    def plan(self):
        h,p=self.fixtures()
        return make_plan(h,p,day='2026-09-20',backend_version='0.16.65',visits=12,timeline=180,users=5,seed=42)
    def write_runs(self,root,mutate=None):
        plan=self.plan();folders=[];reads=[];screens=[]
        for i,variant in enumerate(('streamlit','react','react','streamlit')):
            label=('A1','B1','B2','A2')[i];folder=root/label;folder.mkdir();folders.append(folder)
            events=[]
            for visit,action,menu,topic in expected_targets(plan):
                render=f'{label}-{visit}-{action}';trace='trace-'+render
                event={'visit':visit,'action':action,'menu':menu,'topic':topic,'status':'ok','latency_ms':100 if variant=='streamlit' else 70,'render_id':render,'reads':[]}
                if action!='sources':
                    read={'trace_id':trace,'operation':'home','duration_ms':1,'cached':False,'trace_sent':True}
                    if variant=='react':event['reads']=[read]
                    else:screens.append({'render_id':render,'mode':'로컬 DB 직접 연결','navigation_mode':'session','outcome':'ok','reads':[read]})
                    reads.append({'trace_id':trace,'source':'ui' if variant=='streamlit' else 'api','transport':'local' if variant=='streamlit' else 'service',
                       'version':'0.16.65','sql_observed':True,'sql_queries':0,'sql_errors':0,'error_type':None,'engine_initialized':False,'backend_config_sha256':'same'})
                events.append(event)
            summary={'variant':variant,'run_label':label,'completed':True,'visit_failures':0,'skipped_capacity':0,'cleanup_errors':[],
              'responses_stable':True,'server_evidence_valid':True,'cache_window_valid':True,'plan_sha256':plan['plan_sha256'],'backend_version':'0.16.65',
              'browser_version':'same','browser_settings':{'headless':True},'resources':plan['resources'],'cache_generation_sha256':'generation',
              'react_build':{'id':'same'} if variant=='react' else None,'expected_actions':[[r['visit'],r['action']] for r in events]}
            if mutate:mutate(summary,events,reads,screens)
            (folder/'plan.json').write_text(json.dumps(plan),encoding='utf-8');(folder/'summary.json').write_text(json.dumps(summary),encoding='utf-8')
            (folder/'events.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in events),encoding='utf-8')
        (root/'reads.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in reads),encoding='utf-8')
        (root/'screens.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in screens),encoding='utf-8')
        return folders
    def compare(self,mutate=None,logs=True):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folders=self.write_runs(root,mutate)
            return compare_runs(folders,server_reads=root/'reads.jsonl' if logs else None,server_screens=root/'screens.jsonl' if logs else None)
    def test_monitor_keeps_default_and_opt_in_nginx(self):
        from unittest.mock import patch

        import monitor_resources
        calls=[]
        def fake(args):calls.append(args);return ''
        with patch.object(monitor_resources,'command',fake):
            monitor_resources.containers_snapshot()
            self.assertEqual(calls[0][-2:],['db','redis'])
            calls.clear();monitor_resources.containers_snapshot(include_nginx=True)
            self.assertEqual(calls[0][-3:],['db','redis','nginx'])
    def test_immutable_deterministic_plan(self):
        a=self.plan();self.assertEqual(a,self.plan());checked_plan(a)
        a['visits'][0]['topic']=1
        with self.assertRaises(ValueError):checked_plan(a)
    def test_plan_keeps_same_ids_and_full_journey(self):
        plan=self.plan();self.assertTrue(any(v['actions']==['home','menu','detail_full','sources','graph','back'] for v in plan['visits']))
        self.assertTrue(all(v['topic']>0 for v in plan['visits']))
    def test_no_published_keyword_pages_cannot_silently_run_home_only(self):
        h,p=self.fixtures()
        for page in p.values():page['opinion']=None
        with self.assertRaises(ValueError):make_plan(h,p,day='2026-09-20',backend_version='0.16.65')
    def test_verified_artificial_data_exercises_formula_only(self):
        # This synthetic test is not benchmark evidence; never packaged as measured results.
        result=self.compare();self.assertTrue(result['eligible_for_comparison'],result['issues'])
        self.assertEqual(result['reduction_percent']['home']['mean'],30)
        self.assertIsNone(result['confidence_interval'])
    def test_missing_logs_cannot_produce_improvement(self):
        result=self.compare(logs=False);self.assertFalse(result['eligible_for_comparison']);self.assertEqual(result['reduction_percent'],{})
    def test_sql_fallback_invalidates_cache_only_comparison(self):
        def change(s,e,r,c):r[-1]['sql_queries']=1
        self.assertEqual(self.compare(change)['reduction_percent'],{})
    def test_changed_backend_config_blocks_comparison(self):
        def change(s,e,r,c):
            if s['variant']=='react':r[-1]['backend_config_sha256']='different'
        self.assertFalse(self.compare(change)['eligible_for_comparison'])
    def test_wrong_target_even_with_same_action_counts_is_rejected(self):
        def change(s,e,r,c):
            if s['variant']=='react':e[0]['menu']='wrong'
        self.assertEqual(self.compare(change)['reduction_percent'],{})
    def test_response_changes_and_ttl_expiry_block_comparison(self):
        for key in ('responses_stable','cache_window_valid'):
            def change(s,e,r,c,key=key):s[key]=False
            self.assertFalse(self.compare(change)['eligible_for_comparison'])
    def test_missing_actions_and_generator_skips_not_fast_successes(self):
        def change(s,e,r,c):e.pop();s['skipped_capacity']=1
        self.assertFalse(self.compare(change)['eligible_for_comparison'])
    def test_server_evidence_is_run_target_time_bound(self):
        plan=self.plan();now=datetime.now(UTC)
        proof={'passed':True,'run_label':'A1','plan_sha256':plan['plan_sha256'],'resources':plan['resources'],'version':'0.16.65','minimum_ttl_seconds':1000,'checked_at_utc':now.isoformat()}
        self.assertEqual(check_evidence(proof,plan,'A1',now),[])
        self.assertTrue(check_evidence(proof,plan,'B1',now))
        self.assertTrue(check_evidence(proof,plan,'A1',now+timedelta(minutes=6)))
        proof['minimum_ttl_seconds']=10;self.assertTrue(check_evidence(proof,plan,'A1',now))


class FrontendInstallerTest(unittest.TestCase):
    def archive(self,path,unsafe=False):
        from zipfile import ZipFile
        with ZipFile(path,'w') as z:
            for name,body in {'frontend/package.json':'{"version":"new"}','scripts/bench_frontend_ab.py':'# new runner','compose.frontend-ab.yaml':'services: {}',
                 'src/progcons/api.py':'BAD CORE UPDATE','.env':'BAD PRIVATE UPDATE','data/private.json':'BAD DATA UPDATE','frontend/.env.local':'BAD PRIVATE FRONTEND UPDATE'}.items():
                z.writestr('progcons-news-poc/'+name,body)
            if unsafe:z.writestr('../escape','bad')
    def project(self,root):
        (root/'src/progcons').mkdir(parents=True);(root/'src/progcons/api.py').write_text('existing core')
        (root/'pyproject.toml').write_text('existing metadata');(root/'.env').write_text('private secret')
        (root/'frontend').mkdir();(root/'frontend/package.json').write_text('old')
        (root/'frontend/.env.local').write_text('private frontend')
        (root/'data').mkdir();(root/'data/private.json').write_text('private data')
    def test_extension_preserves_private_and_core_files_and_is_idempotent(self):
        from apply_frontend_update import apply
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'project';self.project(root);archive=Path(tmp)/'update.zip';self.archive(archive)
            before={p:str(p.read_text()) for p in (root/'.env',root/'src/progcons/api.py',root/'data/private.json',root/'frontend/.env.local')}
            preview=apply(archive,root,True);self.assertTrue(preview['changed']);self.assertEqual((root/'frontend/package.json').read_text(),'old')
            result=apply(archive,root);self.assertTrue(Path(result['backup']).is_dir())
            for p,value in before.items():self.assertEqual(p.read_text(),value)
            self.assertEqual(apply(archive,root)['changed'],[])
    def test_unsafe_archive_is_rejected_before_write(self):
        from apply_frontend_update import apply
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'project';self.project(root);archive=Path(tmp)/'update.zip';self.archive(archive,True)
            with self.assertRaises(ValueError):apply(archive,root)
            self.assertEqual((root/'frontend/package.json').read_text(),'old')

if __name__=='__main__':unittest.main()
