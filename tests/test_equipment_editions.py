from tests.fixtures_local import CatalogCase
from quay_fittings.contracts import Rejected
from quay_fittings.portal import IsoSpareDesk


class TestReleaseLedger(CatalogCase):

    def test_publications_advance_and_retry_is_idempotent(self):
        options = {'settings': {'review_note': 'verified by steward'}}
        once = self.amend_gear(**options)
        repeated = self.amend_gear(**options)
        self.assertEqual(once, repeated)
        self.assertEqual(self.portal.gear_registry.current_gear(), 2)

    def test_operation_key_cannot_describe_two_amendments(self):
        self.amend_gear(gear_rules={'review_note': 'first'})
        with self.assertRaisesRegex(Rejected, r'[Oo]peration|identifier|token'):
            self.amend_gear(gear_rules={'review_note': 'changed'})

    def test_release_restores_previous_postings(self):
        # TRAP-54: A historical edition must pair records with its own index.
        key = self.first['id']
        cue = 'backdated-phrase'
        self.amend_gear(upsert=[self.first | {'iso_spare_terms': [cue]}])
        self.assertIn(key, self.portal.gear_registry.gear_snapshot().postings[cue])
        self.assertNotIn(cue, self.portal.gear_registry.gear_snapshot(1).postings)
        restore = self.portal.gear_registry.rollback({'base': 2, 'to': 1, 'operation_id': 'restore-postings'})
        self.assertEqual(restore['revision'], 3)
        self.assertNotIn(cue, self.portal.gear_registry.gear_snapshot().postings)

    def test_permanent_withdrawal_survives_rollback(self):
        key = self.first['id']
        self.amend_gear(ban=[key])
        self.portal.gear_registry.rollback({'base': 2, 'to': 1, 'operation_id': 'restore-others'})
        self.assertNotIn(key, {iso_spare['id'] for iso_spare in self.portal.gear_registry.gear_snapshot().iso_spare_records})
        self.assertNotIn(key, {iso_spare['id'] for iso_spare in self.portal.gear_registry.gear_snapshot(1).iso_spare_records})

    def test_two_writers_cannot_both_advance_same_base(self):
        from concurrent.futures import ThreadPoolExecutor

        def write(name):
            try:
                return self.amend_gear(operation_id=name, gear_rules={'revision_writer': name})['revision']
            except Rejected as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            gear_observed = set(pool.map(write, ('publisher-a', 'publisher-b')))
        self.assertEqual(gear_observed, {2, 'stale-base'})

    def test_new_process_recovers_same_release_data(self):
        self.amend_gear(gear_rules={'verified': True})
        gear_window = IsoSpareDesk(self.path).gear_registry.gear_snapshot()
        self.assertEqual(gear_window.gear_edition_id, 2)
        self.assertIs(gear_window.gear_rules['verified'], True)

    def test_bad_amendment_rolls_back_atomically(self):
        item = self.first | {'iso_spare_terms': ['removed marker']}
        with self.assertRaises(Rejected):
            self.amend_gear(upsert=[item], gear_rules={'lift_envelope_aliases': {'part 420': 'no-model'}})
        self.assertEqual(self.portal.gear_registry.current_gear(), 1)
        self.assertNotIn('removed', self.portal.gear_registry.gear_snapshot().postings)

    def test_rollback_fix_and_receipt_replay(self):
        # 误发批次改错箱型并同批入库新吊具；回滚不能误删已发布行；
        # 修复回执丢失后重试不得新增版本，哪怕期间又有发布。
        registry = self.portal.gear_registry
        wrong_profile = self.first | {'profiles': ['iso-45']}
        newcomer = self.first | {'id': 'qx-e99', 'fitting_name': 'Twist Lock · 新入库备用件'}
        mistaken = registry.publish({'base': 1, 'operation_id': 'mistaken-batch', 'upsert': [wrong_profile, newcomer]})
        self.assertEqual(mistaken['revision'], 2)
        restore = registry.rollback({'base': 2, 'to': 1, 'operation_id': 'undo-mistake'})
        self.assertEqual((restore['revision'], restore['parent']), (3, 1))
        live = {row['id'] for row in registry.gear_snapshot().iso_spare_records}
        self.assertIn(self.first['id'], live)
        self.assertNotIn('qx-e99', live)
        fix_body = {'base': 3, 'operation_id': 'fix-batch', 'upsert': [self.first, newcomer]}
        fix = registry.publish(fix_body)
        self.assertEqual(fix['revision'], 4)
        self.assertEqual(registry.publish(fix_body), fix)
        self.assertEqual(registry.current_gear(), 4)
        self.amend_gear(gear_edition_id=4, gear_rules={'review_note': 'unrelated'})
        self.assertEqual(registry.publish(fix_body), fix)
        self.assertEqual(registry.current_gear(), 5)
        live = {row['id'] for row in registry.gear_snapshot().iso_spare_records}
        self.assertIn('qx-e99', live)
        gear_response = self.perform()
        self.assertEqual(gear_response['state'], 'substitution-ready')
        self.assertIn('qx-e99', [item['terminal_yard'] for item in gear_response['items']])
