import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace
from xml.etree import ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parent))
import agent
import kaspi_http
spec=importlib.util.spec_from_file_location('pc_setup',Path(__file__).with_name('setup.py'))
setup=importlib.util.module_from_spec(spec);spec.loader.exec_module(setup)


class AgentTests(unittest.TestCase):
    def test_http_never_follows_redirect_with_key(self):
        response=Mock(status_code=302)
        with patch('agent.requests.request',return_value=response) as request:
            with self.assertRaisesRegex(RuntimeError,'HTTP 302'):
                agent.api('synthetic-secret','manifest/')
            self.assertIs(request.call_args.kwargs['allow_redirects'],False)
            self.assertEqual(request.call_count,1)

    def test_transient_site_failure_retries_identical_body(self):
        responses=[Mock(status_code=503),Mock(status_code=200)]
        responses[-1].json.return_value={'saved':107}
        with patch('agent.requests.request',side_effect=responses) as request,patch('agent.time.sleep'):
            payload={'synthetic':'observations'}
            self.assertEqual(agent.api('synthetic-secret','observations/',payload),{'saved':107})
            self.assertEqual(request.call_count,2)
            self.assertEqual(request.call_args_list[0].kwargs['json'],payload)
            self.assertEqual(request.call_args_list[1].kwargs['json'],payload)

    def test_complete_107_product_pipeline_and_partial_rejection(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent=Path(temporary);folder=parent/'run';folder.mkdir()
            url='https://kaspi.kz/shop/p/filter-123456789/'
            manifest={'batch_id':1,'source_sha256':'f'*64,'city_id':kaspi_http.CITY,
                'own_merchant_id':'30363568','products':[
                    {'sku':str(i),'title':'Synthetic','cards':[{'card_id':'123456789','url':url}]}
                    for i in range(107)]}
            kaspi_http.write_json(parent/'input.json',manifest)
            data,cards,digest=kaspi_http.load_products(parent/'input.json')
            fake_response=Mock(status_code=200,headers={'Content-Type':'application/json'})
            raw={'total':1,'offers':[{'merchantId':'other','merchantName':'Synthetic seller',
                'masterSku':'123456789','merchantSku':'other','price':2000,'preorder':14,
                'deliveryType':'DELIVERY','deliveryOptions':{'DELIVERY':{'deliveryDays':14}}}]}
            fake_response.content=json.dumps(raw).encode()
            fake_response.json.return_value=raw
            session=Mock();session.post.return_value=fake_response
            record=kaspi_http.HttpCollector(session).collect(cards['123456789'],folder/'raw')
            records={'123456789':record}
            kaspi_http.write_json(folder/'progress.json',{'records':records})
            kaspi_http.export(folder,data,cards,records,'CANDIDATE_CARD_PASS_FINISHED','',digest,60)
            payload=agent.build_payload(manifest,folder)
            self.assertEqual(len(payload['monitoring_snapshot']['products']),107)
            self.assertEqual(payload['monitoring_snapshot']['offers'][0]['preorder'],14)
            record['offers_complete']=False
            kaspi_http.write_json(folder/'progress.json',{'records':records})
            with self.assertRaisesRegex(ValueError,'Incomplete pass'):
                agent.build_payload(manifest,folder)

    def test_site_502_waits_for_deployment_without_changing_payload(self):
        responses=[Mock(status_code=502) for _ in range(4)]+[Mock(status_code=200)]
        responses[-1].json.return_value={'saved_cards':1,'created':0}
        payload={'status':'card_evidence','cards':[{'card_id':'synthetic'}]}
        with patch('agent.requests.request',side_effect=responses) as request, patch('agent.time.sleep') as sleep:
            self.assertEqual(agent.api('synthetic-secret','observations/',payload)['saved_cards'],1)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[10,20,40,60])
        self.assertTrue(all(c.kwargs['json'] is payload for c in request.call_args_list))

    def test_persistent_502_stops_after_bounded_retries(self):
        with patch('agent.requests.request',return_value=Mock(status_code=502)) as request, patch('agent.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'HTTP 502'):
                agent.api('synthetic-secret','observations/',{'synthetic':True})
        self.assertEqual(request.call_count,6)

    def test_installer_continues_inside_its_venv_before_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            windows = SimpleNamespace(name='nt',environ={'LOCALAPPDATA':temporary})
            with patch.object(setup,'os',windows), patch.object(setup.venv,'EnvBuilder') as builder, \
                    patch.object(setup.subprocess,'run') as run, \
                    patch.object(setup,'getpass',side_effect=AssertionError('base Python must not ask for key')):
                setup.main()
            self.assertEqual(run.call_count,2)
            self.assertIn('pip',run.call_args_list[0].args[0])
            self.assertEqual(Path(run.call_args_list[1].args[0][0]).name,'python.exe')
            self.assertEqual(Path(run.call_args_list[1].args[0][1]).name,'setup.py')

    def test_pipeline_prices_before_characteristics_same_manifest(self):
        import card_details
        manifest = {'batch_id': 12, 'products': []}
        events = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            def prices():
                events.append('prices')
                agent.write_json(root / 'last_run.json', {'status': 'complete'})
                return manifest
            def details(**kwargs):
                self.assertIs(kwargs['manifest'], manifest)
                events.append('details')
            with patch.object(agent, 'ROOT', root), patch.object(agent, 'run', side_effect=prices), \
                    patch.object(card_details, 'collect', side_effect=details):
                agent.run_pipeline()
            self.assertEqual(events, ['prices', 'details'])
            self.assertEqual(json.loads((root / 'last_run.json').read_text())['characteristics_status'], 'complete')

    def test_failed_prices_skip_details_and_failed_details_keep_prices(self):
        import card_details
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(agent, 'ROOT', root), patch.object(agent, 'run', side_effect=RuntimeError('prices')), \
                    patch.object(card_details, 'collect') as details:
                with self.assertRaisesRegex(RuntimeError, 'prices'):
                    agent.run_pipeline()
                details.assert_not_called()
            with patch.object(agent, 'ROOT', root), patch.object(agent, 'run', return_value={}), \
                    patch.object(card_details, 'collect', side_effect=RuntimeError('details')):
                with self.assertRaisesRegex(RuntimeError, 'details'):
                    agent.run_pipeline()
            state = json.loads((root / 'last_run.json').read_text())
            self.assertEqual(state['status'], 'characteristics_failed')
            self.assertEqual(state['prices_status'], 'complete')

    def test_update_preserves_key_and_results(self):
        import update_and_run
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'package'; source.mkdir()
            root = Path(temporary) / 'installed'; root.mkdir()
            for name in update_and_run.FILES:
                (source / name).write_text('new')
            (root / 'connection.dpapi').write_bytes(b'existing encrypted key')
            (root / 'task.xml').write_text('existing schedule')
            (root / 'last_run.json').write_text('existing results')
            update_and_run.install_files(source, root)
            self.assertEqual((root / 'agent.py').read_text(), 'new')
            self.assertEqual((root / 'connection.dpapi').read_bytes(), b'existing encrypted key')
            self.assertEqual((root / 'task.xml').read_text(), 'existing schedule')
            self.assertEqual((root / 'last_run.json').read_text(), 'existing results')
            (source / 'card_details.py').unlink()
            (root / 'agent.py').write_text('preserved')
            with self.assertRaises(RuntimeError):
                update_and_run.install_files(source, root)
            self.assertEqual((root / 'agent.py').read_text(), 'preserved')

    def test_scheduled_task_uses_almaty_and_least_privilege(self):
        ns={'t':'http://schemas.microsoft.com/windows/2004/02/mit/task'}
        task=ET.fromstring(setup.task_xml(Path('C:/Users/Owner/Kaspi Monitor'),'S-1-5-synthetic',daily=True))
        self.assertTrue(task.find('.//t:StartBoundary',ns).text.endswith('+05:00'))
        self.assertEqual(task.find('.//t:LogonType',ns).text,'InteractiveToken')
        self.assertEqual(task.find('.//t:RunLevel',ns).text,'LeastPrivilege')
        self.assertEqual(task.find('.//t:DaysInterval',ns).text,'1')
        self.assertIn('T02:00:00+05:00',task.find('.//t:StartBoundary',ns).text)
        self.assertIsNone(task.find('.//t:DaysOfWeek',ns))
        self.assertEqual(task.find('.//t:MultipleInstancesPolicy',ns).text,'IgnoreNew')
        self.assertEqual(task.find('.//t:Arguments',ns).text,'"C:/Users/Owner/Kaspi Monitor/agent.py"')

    def test_continuation_updater_runs_only_characteristics(self):
        import update_and_run
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)/'KaspiMonitor107';root.mkdir()
            (root/'connection.dpapi').write_bytes(b'existing-key')
            windows=SimpleNamespace(name='nt',environ={'LOCALAPPDATA':temporary})
            with patch.object(update_and_run,'os',windows), \
                    patch.dict(sys.modules,{'msvcrt':SimpleNamespace(locking=Mock(),LK_NBLCK=1)}), \
                    patch.object(update_and_run,'install_files') as install, \
                    patch('recovery.configure_task'), \
                    patch.object(update_and_run.subprocess,'call',return_value=0) as run, \
                    patch.object(sys,'argv',['update_and_run.py','--details']):
                self.assertEqual(update_and_run.main(),0)
            install.assert_called_once()
            self.assertEqual(Path(run.call_args.args[0][-1]),root/'card_details.py')
            self.assertNotIn('agent.py',run.call_args.args[0])


if __name__=='__main__':
    unittest.main()


