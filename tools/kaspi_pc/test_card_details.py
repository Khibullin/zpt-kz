import unittest
import hashlib
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
import tempfile
from unittest.mock import Mock,patch
import agent
import card_details
from card_details import CardText


class CardTextTests(unittest.TestCase):
    def test_visible_quantity_and_article_no_script_execution(self):
        parser=CardText()
        parser.feed('<h1>EEP диски</h1><div>Артикул производителя</div><div>15A130004</div>'
                    '<div>Количество в комплекте</div><div>2</div>'
                    '<script>throw new Error("never execute");</script><style>body{}</style>')
        text=parser.result()
        self.assertIn('15A130004',text);self.assertIn('комплекте\n2',text)
        self.assertNotIn('throw',text);self.assertNotIn('body{}',text)

    def test_structured_product_data_excludes_seller_prices(self):
        parser=CardText()
        parser.feed('<script type="application/ld+json">{"@type":"Product","sku":"x","brand":{"name":"EEP"},'
                    '"additionalProperty":[{"name":"Количество","value":2}],"offers":{"price":999}}</script>')
        text=parser.result()
        self.assertIn('EEP',text);self.assertIn('Количество',text)
        self.assertNotIn('999',text)


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        (self.root/'connection.dpapi').write_bytes(b'synthetic-encrypted-key')
        self.cards={str(i):{'card_id':str(i),'url':f'https://kaspi.kz/shop/p/filter-{i}/'} for i in range(1,4)}
        self.manifest={'batch_id':7,'source_sha256':'f'*64,'city_id':'750000000',
            'products':[{'sku':'synthetic','cards':list(self.cards.values())}]}
        self.folder=self.root/'evidence'/'20261220T100000Z-old'
        self.folder.mkdir(parents=True)
        agent.write_json(self.folder/'manifest.json',self.manifest)

    def capture(self,cid,ack=False,age=0):
        raw=b'<h1>Synthetic filter</h1><div>Article and characteristics</div>'
        (self.folder/(cid+'.html')).write_bytes(raw)
        payload={'batch_id':7,'source_sha256':'f'*64,'status':'card_evidence','cards':[{
            'card_id':cid,'source_url':self.cards[cid]['url'],'http_status':200,'city_id':'750000000',
            'body_sha256':hashlib.sha256(raw).hexdigest(),
            'checked_at':(datetime.now(timezone.utc)-timedelta(hours=age)).isoformat(),
            'text':'Synthetic article and characteristics'}]}
        agent.write_json(self.folder/(cid+'.json'),payload)
        if ack:
            agent.write_json(self.folder/(cid+'.receipt.json'),{'saved_cards':1,'created':1})
        return payload

    def context(self,api):
        session=Mock()
        response=Mock(status_code=200)
        response.content=b'<h1>Synthetic filter</h1><div>Article and characteristics</div>'
        session.get.return_value=response
        return session,patch.multiple(agent,api=api,protect=Mock(return_value=b'synthetic-secret'))

    def test_resume_skips_received_and_uploads_pending_without_refetch(self):
        self.capture('1',ack=True)
        pending=self.capture('2')
        api=Mock(return_value={'saved_cards':1,'created':1})
        session,credentials=self.context(api)
        with credentials,patch('card_details.requests.Session') as factory,patch('card_details.time.sleep'):
            factory.return_value.__enter__.return_value=session
            card_details.collect(self.manifest,root=self.root)
        self.assertEqual(session.get.call_count,1)
        self.assertEqual(session.get.call_args.args[0],self.cards['3']['url']+'?c=750000000')
        self.assertEqual(api.call_count,2)
        self.assertEqual(api.call_args_list[0].args[2],pending)
        coverage=json.loads((self.folder/'coverage.json').read_text())
        self.assertTrue(coverage['complete'])
        self.assertEqual(coverage['cards'],['1','2','3'])
        self.assertEqual(len(list((self.root/'evidence').iterdir())),1)

    def test_repeated_502_keeps_pending_and_next_run_never_refetches_it(self):
        self.capture('1',ack=True)
        api=Mock(side_effect=RuntimeError('Site API HTTP 502'))
        session,credentials=self.context(api)
        with credentials,patch('card_details.requests.Session') as factory,patch('card_details.time.sleep'):
            factory.return_value.__enter__.return_value=session
            with self.assertRaisesRegex(RuntimeError,'502'):
                card_details.collect(self.manifest,root=self.root)
        self.assertTrue((self.folder/'2.json').is_file())
        self.assertFalse((self.folder/'2.receipt.json').exists())
        self.assertEqual(session.get.call_count,1)
        api=Mock(return_value={'saved_cards':1,'created':0})
        session,credentials=self.context(api)
        with credentials,patch('card_details.requests.Session') as factory,patch('card_details.time.sleep'):
            factory.return_value.__enter__.return_value=session
            card_details.collect(self.manifest,root=self.root)
        self.assertEqual(session.get.call_count,1)
        self.assertEqual(session.get.call_args.args[0],self.cards['3']['url']+'?c=750000000')

    def test_scope_change_stale_and_corrupt_bytes_are_not_reused(self):
        self.capture('1',ack=True)
        self.assertIsNotNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1']))
        changed={**self.manifest,'source_sha256':'e'*64}
        self.assertIsNone(card_details.cached_card(self.folder,'1',changed,self.cards['1']))
        changed_card={**self.cards['1'],'url':'https://kaspi.kz/shop/p/other-1/'}
        self.assertIsNone(card_details.cached_card(self.folder,'1',self.manifest,changed_card))
        self.capture('1',age=7)
        self.assertIsNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1']))
        self.capture('1')
        (self.folder/'1.html').write_bytes(b'changed')
        self.assertIsNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1']))

    def test_corrupt_receipt_reuploads_saved_capture(self):
        self.capture('1',ack=True)
        (self.folder/'1.receipt.json').write_text('broken')
        self.assertFalse(card_details.acknowledged(self.folder,'1'))
        self.assertIsNotNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1']))

    def test_overnight_continuation_of_279_cards_resumes_at_96_through_301(self):
        self.cards={str(i):{'card_id':str(i),'url':f'https://kaspi.kz/shop/p/filter-{i}/'} for i in range(1,280)}
        self.manifest['products'][0]['cards']=list(self.cards.values())
        agent.write_json(self.folder/'manifest.json',self.manifest)
        for i in range(1,96):
            self.capture(str(i),ack=True,age=12)
        old=(self.folder/'1.json').read_bytes()
        api=Mock(return_value={'saved_cards':1,'created':1})
        session,credentials=self.context(api)
        normal=session.get.return_value
        redirect=Mock(status_code=301,headers={'Location':'/shop/p/canonical-filter-96/'})
        session.get.side_effect=[redirect]+[normal]*184
        with credentials,patch('card_details.requests.Session') as factory,patch('card_details.time.sleep'),patch('builtins.print'):
            factory.return_value.__enter__.return_value=session
            card_details.collect(self.manifest,root=self.root,resume=True)
        self.assertEqual(session.get.call_count,185)
        self.assertEqual(session.get.call_args_list[0].args[0],self.cards['96']['url']+'?c=750000000')
        self.assertEqual(api.call_count,184)
        self.assertEqual((self.folder/'1.json').read_bytes(),old)
        coverage=json.loads((self.folder/'coverage.json').read_text())
        self.assertEqual(len(coverage['cards']),279)
        self.assertTrue(coverage['complete'])

    def test_overnight_reuse_requires_receipt_and_exact_scope(self):
        self.capture('1',ack=True,age=12)
        self.assertIsNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1']))
        self.assertIsNotNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1'],resume=True))
        changed={**self.manifest,'batch_id':99}
        self.assertIsNone(card_details.cached_card(self.folder,'1',changed,self.cards['1'],resume=True))
        (self.folder/'1.receipt.json').unlink()
        self.assertIsNone(card_details.cached_card(self.folder,'1',self.manifest,self.cards['1'],resume=True))


class RedirectTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.card={'card_id':'179333322','url':'https://kaspi.kz/shop/p/filter-179333322/'}

    def test_redirect_types_follow_relative_same_card_and_preserve_almaty(self):
        for code in (301,302,303,307,308):
            with self.subTest(code=code):
                final=Mock(status_code=200)
                session=Mock()
                session.get.side_effect=[Mock(status_code=code,headers={'Location':'/shop/p/canonical-filter-179333322/'}),final]
                with patch('card_details.time.sleep'):
                    response,url,history=card_details.fetch_card(session,self.card,self.folder)
                self.assertIs(response,final)
                self.assertEqual(url,'https://kaspi.kz/shop/p/canonical-filter-179333322/?c=750000000')
                self.assertEqual(len(history),2)
                self.assertTrue(all(c.kwargs['allow_redirects'] is False for c in session.get.call_args_list))

    def test_different_product_host_protocol_city_and_login_are_not_followed(self):
        for location in ('https://other.example/shop/p/filter-179333322/',
                         '//kaspi.kz.other.example/shop/p/filter-179333322/',
                         'http://kaspi.kz/shop/p/filter-179333322/',
                         'https://user:pass@kaspi.kz/shop/p/filter-179333322/',
                         '/shop/p/filter-111111111/', '/login/', '/captcha/',
                         '/shop/p/filter-179333322/?c=710000000'):
            with self.subTest(location=location):
                session=Mock()
                session.get.return_value=Mock(status_code=301,headers={'Location':location})
                with self.assertRaisesRegex(RuntimeError,'не принято'):
                    card_details.fetch_card(session,self.card,self.folder)
                self.assertEqual(session.get.call_count,1)

    def test_loop_missing_location_and_long_chain_stop(self):
        session=Mock()
        session.get.return_value=Mock(status_code=301,headers={'Location':self.card['url']})
        with patch('card_details.time.sleep'),self.assertRaisesRegex(RuntimeError,'Циклическое'):
            card_details.fetch_card(session,self.card,self.folder)
        self.assertEqual(session.get.call_count,1)
        session.get.reset_mock()
        session.get.return_value=Mock(status_code=301,headers={})
        with self.assertRaisesRegex(RuntimeError,'нет адреса'):
            card_details.fetch_card(session,self.card,self.folder)
        self.assertEqual(session.get.call_count,1)
        session.get.reset_mock()
        session.get.side_effect=[Mock(status_code=301,headers={'Location':f'/shop/p/canonical-{i}-179333322/'}) for i in range(4)]
        with patch('card_details.time.sleep'),self.assertRaisesRegex(RuntimeError,'превышено'):
            card_details.fetch_card(session,self.card,self.folder)
        self.assertEqual(session.get.call_count,4)

    def test_access_denial_is_returned_without_followup(self):
        for code in (401,403,405,429):
            session=Mock()
            session.get.return_value=Mock(status_code=code)
            response,_,_=card_details.fetch_card(session,self.card,self.folder)
            self.assertEqual(response.status_code,code)
            self.assertEqual(session.get.call_count,1)


