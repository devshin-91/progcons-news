"""HTTP routing with isolated settings; supports full pytest and unittest discovery."""
import base64
from contextlib import nullcontext
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import MagicMock, patch

from _security_api_support import isolated_security_api
from fastapi.testclient import TestClient


class PublicReadSecurityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = cls.enterClassContext(isolated_security_api(
            api_write_token='test-only-token-'+'a'*40, openai_api_key='unused-test-key'
        ))
        cls.client = cls.enterClassContext(TestClient(cls.api.app))

    def setUp(self):
        self.api.settings.rights_profile='research'
        self.api.settings.admin_password='test-admin-only'
        self.loader=self.enterContext(patch.object(self.api,'load_home_cached',return_value={'private_fixture':True}))
        self.raw_feed=self.enterContext(patch.object(self.api,'latest_topic_feed',return_value=[{'private_fixture':True}]))
        self.scope=self.enterContext(patch.object(self.api,'session_scope'))
        session=MagicMock()
        session.scalar.return_value=SimpleNamespace(status='success',model='fixture',prompt_version='fixture',
                                                    result_json='{"private_fixture":true}',verification_json='{}',
                                                    created_at=datetime(2026,10,10,tzinfo=UTC))
        self.scope.return_value.__enter__.return_value=session
        self.live=self.enterContext(patch.object(self.api,'_require_live'))
        self.enterContext(patch.object(self.api,'trace_read',return_value=nullcontext()))

    def test_unpublished_feed_switch_is_denied_before_cache_or_database(self):
        for path in ('/home','/topics'):
            for value in ('false','False','0','off','no'):
                with self.subTest(path=path,value=value):
                    response=self.client.get(path+'?ready_only='+value)
                    self.assertEqual(response.status_code,403,response.text)
                    self.assertNotIn('private_fixture',response.text)
        self.loader.assert_not_called();self.raw_feed.assert_not_called();self.scope.assert_not_called()

    def test_raw_analysis_records_are_not_public_for_existing_or_missing_ids(self):
        for path in ('/topics/1/analysis','/articles/1/analysis','/topics/999999/analysis','/articles/999999/analysis'):
            with self.subTest(path=path):
                response=self.client.get(path);self.assertEqual(response.status_code,404,response.text)
                self.assertNotIn('private_fixture',response.text)
        self.scope.assert_not_called();self.live.assert_not_called()

    def test_write_token_and_admin_basic_do_not_reenable_closed_public_reads(self):
        basic=base64.b64encode(b'admin:test-admin-only').decode()
        for headers in ({'Authorization':'Bearer '+self.api.settings.api_write_token},{'Authorization':'Basic '+basic}):
            for path in ('/home?ready_only=false','/topics?ready_only=false'):
                self.assertEqual(self.client.get(path,headers=headers).status_code,403)
            for path in ('/topics/1/analysis','/articles/1/analysis'):
                self.assertEqual(self.client.get(path,headers=headers).status_code,404)
        self.loader.assert_not_called();self.scope.assert_not_called()

    def test_published_home_and_archive_date_keep_existing_loader_contract(self):
        for query in ('','&ready_only=true'):
            response=self.client.get('/home?briefing_date=2026-10-10&top_limit=5&category_limit=100'+query)
            self.assertEqual(response.status_code,200,response.text)
            self.assertTrue(self.loader.call_args.kwargs['ready_only'])
            self.assertEqual(self.loader.call_args.kwargs['briefing_date'],date(2026,10,10))
        self.scope.assert_not_called()

    def test_public_topic_list_uses_published_home_not_raw_snapshot(self):
        self.loader.return_value={'all_categories':{'it':[{'topic_id':1,'category':'it','published_at':'2026-10-10'}]}}
        response=self.client.get('/topics?briefing_date=2026-10-10')
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()[0]['topic_id'],1)
        self.assertTrue(self.loader.call_args.kwargs['ready_only'])
        self.raw_feed.assert_not_called();self.scope.assert_not_called()

    def test_existing_published_detail_page_opinion_and_framings_remain_available(self):
        for path,loader,payload in (
            ('/topics/1','load_topic_cached',{'topic_id':1}),
            ('/topics/1/page','load_page_cached',{'topic':{'topic_id':1},'opinion':None}),
            ('/topics/1/opinion-analysis','load_opinion_cached',{'status':'success'}),
            ('/topics/1/article-framings','load_framings_cached',[]),
        ):
            with self.subTest(path=path),patch.object(self.api,loader,return_value=payload):
                response=self.client.get(path);self.assertEqual(response.status_code,200,response.text)
                self.assertEqual(response.json(),payload)

    def test_unpublished_detail_and_page_still_reject_loader_denial(self):
        for path,loader in (('/topics/1','load_topic_cached'),('/topics/1/page','load_page_cached')):
            with self.subTest(path=path),patch.object(self.api,loader,side_effect=ValueError('not published')):
                self.assertEqual(self.client.get(path).status_code,404)

    def test_archived_publication_selects_saved_artifact_not_new_unpublished_analysis(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        from progcons.models import Base, PublishedTopicHistory, Topic, TopicAnalysisArtifact
        from progcons.presentation_service import _published_artifact
        engine=create_engine('sqlite:///:memory:')
        try:
            Base.metadata.create_all(engine)
            with Session(engine) as session:
                for topic_id in (1,2):
                    session.add(Topic(id=topic_id,snapshot_at=datetime(2026,10,10),category='it',cluster_key=str(topic_id),
                                      label='fixture',keywords='',article_count=0,publisher_count=0,volume_score=0,
                                      growth_score=0,diversity_score=0,engagement_score=0,issue_score=0))
                for artifact_id,topic_id in ((11,1),(12,1),(21,2)):
                    session.add(TopicAnalysisArtifact(id=artifact_id,topic_id=topic_id,input_hash=str(artifact_id),
                                                      bundle_json='{}',article_framings_json='[]'))
                session.flush()
                session.add(PublishedTopicHistory(topic_id=1,artifact_id=11,published_at=datetime(2026,10,10)))
                session.flush()
                self.assertEqual(_published_artifact(session,1).id,11)
                self.assertIsNone(_published_artifact(session,2))
        finally:engine.dispose()

    def test_synthetic_demo_default_reads_remain_available_without_live_data(self):
        self.api.settings.rights_profile='portfolio'
        with patch.object(self.api,'demo_payload',return_value=({'top_issues':[],'categories':{}},{},{},{})):
            self.assertEqual(self.client.get('/home').status_code,200)
            self.assertEqual(self.client.get('/topics').status_code,200)
        self.loader.assert_not_called();self.scope.assert_not_called()

    def test_raw_comments_endpoint_remains_closed(self):
        self.assertEqual(self.client.get('/articles/1/comments').status_code,404)
        self.scope.assert_not_called()


if __name__=='__main__':main()
