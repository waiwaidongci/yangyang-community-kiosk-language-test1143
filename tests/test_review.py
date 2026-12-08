"""Per-language review of a candidate layout across stations."""
from concurrent.futures import ThreadPoolExecutor
import time
import unittest

from service.errors import ServiceError
from tests.test_operator import OperatorSetup


class ReviewSetup(OperatorSetup):
    def setUp(self):
        self.start()

    def start(self):
        super().start()
        self._prepare_review()

    def _prepare_review(self):
        self.prepare()
        self.feed()
        self.exposures = {}
        self.next_receipt = 0

    def expose(self, station, locale='ar', at=110, receipt=None):
        self.next_receipt += 1
        name = receipt or f'exposure-{station}-{self.next_receipt}'
        result = self.invoke('decide', {
            **self.request, 'locale': locale, 'station': station, 'receipt': name, 'at': at,
        })
        self.exposures[name] = result['selected']
        return name, result

    def label(self, receipt, label, at=None, received=None, event=None):
        self.next_receipt += 1
        data = {'receipt': receipt, 'event': event or f'event-{self.next_receipt}',
                'at': at or 112, 'received': received or 114, 'label': label}
        return self.invoke('feedback', data)

    def review(self, **data):
        payload = {'scope': self.request['scope'], 'locale': 'ar', 'at': 130, **data}
        return self.invoke('review-language-layout', payload)


class LanguageReviewTests(ReviewSetup, unittest.TestCase):
    def test_review_reports_station_loopback_evidence_and_boot_menus(self):
        for station in ('kiosk-04', 'kiosk-07', 'kiosk-09'):
            receipt, result = self.expose(station)
            self.assertEqual(result['selected'], self.alternate)
            if station == 'kiosk-04':
                self.label(receipt, 'looped_back')
            elif station == 'kiosk-07':
                self.label(receipt, 'navigation_completed')
        review = self.review()
        self.assertEqual(review['conclusion'], 'stop_station')
        self.assertEqual(review['conclusion_detail']['stop_stations'], ['kiosk-04'])
        self.assertEqual(sorted(review['boot_menus']), ['kiosk-04', 'kiosk-07', 'kiosk-09'])
        self.assertEqual(review['boot_menus']['kiosk-04'], self.alternate)
        self.assertEqual(review['loopback_evidence'][0]['station'], 'kiosk-04')
        kiosk = {station['station']: station for station in review['stations']}['kiosk-04']
        self.assertEqual(kiosk['counts']['looped_back'], 1)
        self.assertEqual(kiosk['pending'], 0)

    def test_single_failing_station_does_not_stop_the_language(self):
        failing, _ = self.expose('kiosk-04')
        self.label(failing, 'looped_back')
        for station in ('kiosk-07', 'kiosk-09'):
            receipt, _ = self.expose(station)
            self.label(receipt, 'navigation_completed')
        review = self.review()
        self.assertEqual(review['conclusion'], 'stop_station')
        self.assertFalse(review['conclusion_detail']['stop_locale'])
        normal = self.expose('kiosk-07', receipt='after-review', at=131)[1]
        self.assertEqual(normal['selected'], self.alternate)
        self.assertEqual(normal['results'][0]['reason'], 'treatment_layout')

    def test_same_station_is_held_on_normal_menu_after_conclusion(self):
        failing, _ = self.expose('kiosk-04')
        self.label(failing, 'looped_back')
        review = self.review()
        self.assertEqual(review['conclusion'], 'stop_station')
        after = self.expose('kiosk-04', receipt='kiosk-04-after', at=131)[1]
        self.assertEqual(after['selected'], self.base)

    def test_loopback_on_several_stations_stops_the_whole_language(self):
        for station in ('kiosk-04', 'kiosk-07'):
            receipt, _ = self.expose(station)
            self.label(receipt, 'looped_back')
        third, _ = self.expose('kiosk-09')
        self.label(third, 'navigation_completed')
        review = self.review()
        self.assertEqual(review['conclusion'], 'stop_locale')
        self.assertEqual(review['conclusion_detail']['stop_stations'],
                         ['kiosk-04', 'kiosk-07', 'kiosk-09'])
        for station in ('kiosk-07', 'kiosk-09'):
            after = self.expose(station, receipt=f'{station}-after', at=131)[1]
            self.assertEqual(after['selected'], self.base)

    def test_pending_evidence_alone_is_insufficient(self):
        for station in ('kiosk-04', 'kiosk-07', 'kiosk-09'):
            self.expose(station)
        review = self.review()
        self.assertEqual(review['conclusion'], 'insufficient_evidence')
        self.assertEqual(review['reason'], 'sample_below_minimum')

    def test_unreadable_report_still_stops_delivery_immediately(self):
        failing, _ = self.expose('kiosk-04')
        self.label(failing, 'screen_unreadable')
        immediate = self.expose('kiosk-07', receipt='before-review', at=115)[1]
        self.assertEqual(immediate['selected'], self.base)
        self.assertEqual(immediate['results'][0]['reason'], 'unreadable_screen')
        review = self.review()
        self.assertEqual(review['conclusion'], 'stop_locale')
        self.assertEqual(review['reason'], 'unreadable_screen')


class ConclusionImmutabilityTests(ReviewSetup, unittest.TestCase):
    def test_confirmed_conclusion_is_not_rewritten_by_late_ordinary_feedback(self):
        for station in ('kiosk-04', 'kiosk-07'):
            receipt, _ = self.expose(station)
            self.label(receipt, 'looped_back')
        third, _ = self.expose('kiosk-09')
        self.label(third, 'navigation_completed')
        first = self.review()
        self.assertEqual(first['conclusion'], 'stop_locale')
        late = self.expose('kiosk-09', receipt='late-exposure', at=132)[1]
        self.assertEqual(late['selected'], self.base)
        retry = self.review(review='second-review')
        self.assertTrue(retry['reused'])
        self.assertEqual(retry['conclusion'], 'stop_locale')
        self.assertEqual(retry['reused'], True)
        self.assertEqual(retry['requested_review'], 'second-review')
        rows = self.invoke('read-locale-review', {'review': first['review']})
        self.assertEqual(rows['conclusion'], 'stop_locale')

    def test_retry_does_not_create_a_second_conclusion(self):
        receipt, _ = self.expose('kiosk-04')
        self.label(receipt, 'looped_back')
        self.review()
        again = self.review()
        self.assertTrue(again['reused'])
        with self.app.storage.connection() as db:
            count = db.execute('SELECT count(*) FROM locale_review').fetchone()[0]
        self.assertEqual(count, 1)

    def test_explicit_review_identifier_cannot_be_reused_elsewhere(self):
        first = self.review(review='language-review')
        with self.assertRaises(ServiceError) as raised:
            self.review(review='language-review', locale='fr')
        self.assertEqual(raised.exception.code, 'review_collision')

    def test_review_read_by_identifier(self):
        for station in ('kiosk-04', 'kiosk-07'):
            receipt, _ = self.expose(station)
            self.label(receipt, 'looped_back')
        first = self.review()
        read = self.invoke('read-locale-review', {'review': first['review']})
        self.assertEqual(read['stations'], first['stations'])
        self.assertEqual(read['boot_menus'], first['boot_menus'])
        with self.assertRaises(ServiceError) as raised:
            self.invoke('read-locale-review', {'review': 'missing-review'})
        self.assertEqual(raised.exception.code, 'unknown_review')


class ReviewThroughputTests(ReviewSetup, unittest.TestCase):
    def test_32_parallel_reviews_stay_within_p95_budget(self):
        # Insert a distinct conclusion per station's own scope, so all 32
        # review transactions really write rather than replay one snapshot.
        stations = [f'kiosk-{number:02d}' for number in range(1, 33)]
        for index, station in enumerate(stations):
            scope = f'surface-{index:02d}'
            for frame in self.frames:
                self.invoke('bind', {'scope': scope, 'key': frame['key'],
                                     'expected_generation': 0, 'at': 90})
                self.invoke('observe', {**frame, 'scope': scope})
            receipt, result = self.expose(station, receipt=f'parallel-{station}')
            self.assertEqual(result['selected'], self.alternate)
            label = 'looped_back' if station == 'kiosk-04' else 'navigation_completed'
            self.label(receipt, label)

        def worker(index):
            started = time.perf_counter()
            self.invoke('review-language-layout', {
                'scope': f'surface-{index:02d}', 'locale': 'ar', 'at': 130,
            })
            return time.perf_counter() - started

        with ThreadPoolExecutor(max_workers=32) as pool:
            latencies = sorted(pool.map(worker, range(32)))
        p95 = latencies[int(0.95 * len(latencies)) - 1]
        self.assertLessEqual(p95, 0.350, f'P95 review latency was {p95 * 1000:.0f} ms')
