import unittest
from tools.migrate_postgres_storage import canonical_index


class StorageManifestTests(unittest.TestCase):
    def test_equivalent_postgresql_constant_array_casts_compare_equal(self):
        old = "CREATE UNIQUE INDEX one_active_price_update ON public.procurement_priceupdate USING btree (supplier_id) WHERE ((status)::text = ANY ((ARRAY['ready'::character varying, 'running'::character varying])::text[]))"
        new = "CREATE UNIQUE INDEX one_active_price_update ON public.procurement_priceupdate USING btree (supplier_id) WHERE ((status)::text = ANY (ARRAY[('ready'::character varying)::text, ('running'::character varying)::text]))"
        self.assertEqual(canonical_index(old),canonical_index(new))
        self.assertNotEqual(canonical_index(old),canonical_index(new.replace('running','done')))
        self.assertNotEqual(canonical_index(old),canonical_index(new.replace('UNIQUE ','')))

    def test_other_index_semantics_are_not_rewritten(self):
        for value in ["CREATE INDEX x ON t (code)","x WHERE field::text = 'a'::text",
                      "x WHERE field = ANY ((ARRAY['a'::bpchar])::text[])"]:
            self.assertEqual(canonical_index(value),value)
