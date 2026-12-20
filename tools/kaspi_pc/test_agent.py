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


if __name__=='__main__':
    unittest.main()
