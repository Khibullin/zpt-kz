from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace
from xml.etree import ElementTree as ET
import requests
import agent
import recovery
import card_details
import kaspi_http


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_transient_errors_retry_but_access_and_tls_stop(self):
        operation=Mock(side_effect=[requests.Timeout('offline'),recovery.RetryableError('502'),'done'])
        with patch('recovery.time.sleep') as sleep:
            self.assertEqual(recovery.run(operation,self.root,'job'),'done')
        self.assertEqual(operation.call_count,3)
        self.assertEqual(len(sleep.call_args_list),2)
        self.assertEqual(json.loads((self.root/'recovery.json').read_text())['status'],'complete')
        for exc in (RuntimeError('Kaspi HTTP 403'),RuntimeError('Kaspi HTTP 429'),requests.exceptions.SSLError('TLS')):
            operation=Mock(side_effect=exc)
            with patch('recovery.time.sleep') as sleep,self.assertRaises(type(exc)):
                recovery.run(operation,self.root,str(exc))
            operation.assert_called_once();sleep.assert_not_called()

    def test_budget_survives_process_restart_and_is_bounded(self):
        agent.write_json(self.root/'recovery.json',{'key':'job','attempt':5,'status':'running'})
        operation=Mock(side_effect=requests.ConnectionError('offline'))
        with patch('recovery.time.sleep'),self.assertRaisesRegex(RuntimeError,'Не удалось'):
            recovery.run(operation,self.root,'job')
        operation.assert_called_once()
        with self.assertRaisesRegex(RuntimeError,'исчерпано'):
            recovery.run(operation,self.root,'job')
        operation.assert_called_once()

    def test_new_nightly_job_has_its_own_budget(self):
        agent.write_json(self.root/'recovery.json',{'key':'old','attempt':6,'status':'exhausted'})
        self.assertEqual(recovery.run(lambda:42,self.root,'new'),42)

    def test_failed_details_retry_does_not_repeat_prices(self):
        manifest={'batch_id':1,'products':[]}
        (self.root/'connection.dpapi').write_bytes(b'synthetic')
        def prices():
            agent.write_json(self.root/'last_run.json',{'prices_status':'complete'})
            return manifest
        with patch.object(agent,'ROOT',self.root),patch.object(agent,'run',side_effect=prices) as price_run, \
                patch.object(agent,'protect',return_value=b'synthetic-secret'),patch.object(agent,'api',return_value=manifest), \
                patch.object(card_details,'collect',side_effect=[requests.Timeout('offline'),None]) as details,patch('recovery.time.sleep'):
            recovery.run(agent.run_pipeline,self.root,'pipeline:test')
        price_run.assert_called_once()
        self.assertTrue(details.call_args_list[1].kwargs['resume'])
        self.assertEqual(json.loads((self.root/'pipeline.json').read_text())['status'],'complete')

    def test_pending_price_upload_is_retried_without_new_collection(self):
        manifest={'batch_id':1,'source_sha256':'a'*64}
        agent.write_json(self.root/'pending.json',{'batch_id':1,'source_sha256':'a'*64,
            'monitoring_snapshot':{'cards':[{'checked_at':datetime.now(timezone.utc).isoformat()}],'offers':[]}})
        (self.root/'connection.dpapi').write_bytes(b'synthetic')
        with patch.object(agent,'ROOT',self.root),patch.object(agent,'protect',return_value=b'synthetic-secret'), \
                patch.object(agent,'api',side_effect=[manifest,{'saved':107}]),patch.object(agent.subprocess,'run') as process:
            self.assertEqual(agent.run(),manifest)
        process.assert_not_called()
        self.assertFalse((self.root/'pending.json').exists())

    def test_partial_price_checkpoint_is_used_on_retry(self):
        manifest={'batch_id':1,'source_sha256':'a'*64,'city_id':'750000000','products':[{}]*107}
        parent=self.root/'output'/'old';run=parent/'runs'/'one';run.mkdir(parents=True)
        agent.write_json(parent/'input.json',manifest)
        agent.write_json(run/'progress.json',{'records':{'card':{'offers_complete':False,'status':'SOURCE_STOPPED','retryable':True}}})
        agent.write_json(self.root/'price_resume.json',{'parent':str(parent),'manifest':manifest})
        (self.root/'connection.dpapi').write_bytes(b'synthetic')
        with patch.object(agent,'ROOT',self.root),patch.object(agent,'protect',return_value=b'synthetic-secret'), \
                patch.object(agent,'api',return_value=manifest), \
                patch.object(agent.subprocess,'run',return_value=SimpleNamespace(returncode=2)) as process:
            with self.assertRaises(recovery.RetryableError):
                agent.run()
        command=process.call_args.args[0]
        self.assertEqual(command[command.index('--resume')+1],str(run))
        self.assertEqual(len(list((self.root/'output').iterdir())),1)

    def test_task_update_preserves_trigger_actions_identity_and_enabled_state(self):
        import importlib.util
        spec=importlib.util.spec_from_file_location('pc_setup_recovery',Path(__file__).with_name('setup.py'))
        setup=importlib.util.module_from_spec(spec);spec.loader.exec_module(setup)
        xml=setup.task_xml(self.root,'synthetic-SID')
        def execute(command,**kwargs):
            if 'Register-ScheduledTask' in command[-1]:
                return SimpleNamespace(stdout='')
            installed=self.root/'task-recovery.xml'
            return SimpleNamespace(stdout=installed.read_text(encoding='utf-8-sig') if installed.exists() else xml)
        with patch('subprocess.run',side_effect=execute) as process:
            recovery.configure_task(self.root)
        self.assertEqual(process.call_count,3)
        ns={'t':'http://schemas.microsoft.com/windows/2004/02/mit/task'}
        task=ET.fromstring((self.root/'task-recovery.xml').read_text(encoding='utf-8-sig'))
        self.assertEqual(task.find('.//t:RestartOnFailure/t:Count',ns).text,'3')
        self.assertEqual(task.find('.//t:RestartOnFailure/t:Interval',ns).text,'PT5M')
        self.assertIn('T02:00:00+05:00',task.find('.//t:StartBoundary',ns).text)

    def test_manual_launcher_restarts_crash_but_respects_controlled_stop(self):
        import update_and_run
        agent.write_json(self.root/'recovery.json',{'status':'running'})
        with patch.object(update_and_run.subprocess,'call',side_effect=[9,0]) as child,patch('update_and_run.time.sleep') as sleep:
            self.assertEqual(update_and_run.launch(self.root,'card_details.py'),0)
        self.assertEqual(child.call_count,2);sleep.assert_called_once_with(300)
        agent.write_json(self.root/'recovery.json',{'status':'stopped'})
        with patch.object(update_and_run.subprocess,'call',return_value=1) as child,patch('update_and_run.time.sleep') as sleep:
            self.assertEqual(update_and_run.launch(self.root,'card_details.py'),1)
        child.assert_called_once();sleep.assert_not_called()

    def test_stale_worker_lock_file_does_not_prevent_resuming_prices(self):
        manifest={'city_id':'750000000','own_merchant_id':'30363568','products':[
            {'sku':str(i),'title':'Synthetic','cards':[{'card_id':'123456789','url':'https://kaspi.kz/shop/p/filter-123456789/'}]}
            for i in range(107)]}
        source=self.root/'input.json';agent.write_json(source,manifest)
        run=self.root/'run';run.mkdir()
        _,_,digest=kaspi_http.load_products(source)
        agent.write_json(run/'progress.json',{'version':kaspi_http.VERSION,'city_id':kaspi_http.CITY,'input_sha256':digest,'records':{}})
        (run/'worker.lock').write_text('old-dead-pid')
        response=Mock(status_code=200,headers={'Content-Type':'application/json','Age':'0'})
        response.content=b'{"total":0,"offers":[]}'
        response.json.return_value={'total':0,'offers':[]}
        session=Mock();session.post.return_value=response
        with patch('kaspi_http.requests.Session') as factory,patch('kaspi_http.time.sleep'),patch('builtins.print'):
            factory.return_value.__enter__.return_value=session
            result=kaspi_http.main(['--input',str(source),'--resume',str(run)])
        self.assertEqual(result,0)
        session.post.assert_called_once()


if __name__=='__main__':
    unittest.main()
