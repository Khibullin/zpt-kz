"""Upload metadata stays small and follows source writes without changing history."""
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from .activity_metadata import history_metadata
from .models import Activity


class ActivityHistoryMetadataTests(TestCase):
    def test_create_save_and_queryset_update_keep_metadata_in_sync(self):
        raw = {'filename': 'a.json', 'label': 'First', 'payload': {'rows': ['raw']*10000},
               'total_batches': 3, 'next_batch': 2}
        event = Activity.objects.create(action='apify_upload_session', details=raw)
        self.assertEqual(event.history_metadata, history_metadata(raw))
        self.assertNotIn('payload', event.history_metadata)
        event.details = {**raw, 'next_batch': 3, 'next_upload_batch': None}
        event.save(update_fields=['details'])
        event.refresh_from_db()
        self.assertIn('next_upload_batch', event.history_metadata)
        self.assertIsNone(event.history_metadata['next_upload_batch'])
        revised = {**raw, 'label': 'Changed'}
        Activity.objects.filter(pk=event.pk).update(details=revised)
        event.refresh_from_db()
        self.assertEqual(event.details, revised)
        self.assertEqual(event.history_metadata['label'], 'Changed')
        self.assertNotIn('next_upload_batch', event.history_metadata)

    def test_deferred_source_is_not_fetched_when_updating_other_fields(self):
        event = Activity.objects.create(action='manual_buying_upload', details={'filename': 'a.json'})
        slim = Activity.objects.defer('details').get(pk=event.pk)
        with CaptureQueriesContext(connection) as queries:
            slim.action = 'manual_buying_upload'
            slim.save(update_fields=['action'])
        self.assertEqual(len(queries), 1)
        event.refresh_from_db()
        self.assertEqual(event.history_metadata, {'filename': 'a.json'})

    def test_backfill_is_idempotent_and_preserves_source_and_missing_keys(self):
        module = import_module('procurement.migrations.0158_activity_history_metadata')
        raw = {'filename': 'legacy.json', 'schema_version': 2,
               'payload': {'rows': ['unchanged']*1000}, 'total_batches': 2,
               'next_batch': 2}
        legacy = Activity(action='manual_buying_upload', details=raw)
        other = Activity(action='unrelated', details=raw)
        Activity.objects.bulk_create([legacy, other])
        editor = SimpleNamespace(connection=connection)
        module.backfill_history(apps, editor)
        module.backfill_history(apps, editor)
        legacy.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(legacy.details, raw)
        self.assertEqual(legacy.history_metadata, history_metadata(raw))
        self.assertNotIn('next_upload_batch', legacy.history_metadata)
        self.assertIsNone(other.history_metadata)
