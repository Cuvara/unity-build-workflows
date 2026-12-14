"""Offline tests: fake stores that keep state, shaped like the published API schemas. Run: python -m pytest tests/test_sync_iap_products.py"""
import contextlib
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from decimal import Decimal
from pathlib import Path
from unittest import mock

import yaml

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / 'scripts' / 'iap'))
import sync_iap_products as iap  # noqa: E402

APP = 'com.test.game'
HEADER = 'Id,Type,PriceUsd,Name,Description,Active,AssetType,PayoutAssetId,PayoutAmount,Chance\n'
A = iap.Product('pack_a', APP + '.pack_a', Decimal('0.99'), 'Pack A', '80 Gems', True)


def edit(product, **values):
    return iap.Product(**{**vars(product), **values})


class FakeGoogle:
    def __init__(self):
        self.products, self.calls = {}, []

    def __call__(self, method, url, body=None, headers=None, form=False):
        path = urllib.parse.urlsplit(url).path.split('/applications/' + APP)[1]
        self.calls.append((method, path))
        if method == 'GET' and path == '/oneTimeProducts':
            return copy.deepcopy({'oneTimeProducts': list(self.products.values())})
        if path == '/pricing:convertRegionPrices':
            usd = body['price']
            return {'convertedRegionPrices': {'US': {'regionCode': 'US', 'price': usd},
                                              'VN': {'regionCode': 'VN', 'price': {'currencyCode': 'VND', 'units': '25000'}}},
                    'convertedOtherRegionsPrice': {'usdPrice': usd, 'eurPrice': dict(usd, currencyCode='EUR')}, 'regionVersion': {'version': '2025/03'}}
        if path == '/oneTimeProducts:batchUpdate':
            for request in body['requests']:
                assert request['regionsVersion'] == {'version': '2025/03'}
                new, id = request['oneTimeProduct'], request['oneTimeProduct']['productId']
                assert id in self.products or request['allowMissing']
                old = self.products.setdefault(id, {'productId': id, 'regionsVersion': {'version': '2025/03'}})
                states = {o['purchaseOptionId']: o['state'] for o in old.get('purchaseOptions', [])}
                for field in request['updateMask'].split(','):
                    old[field] = copy.deepcopy(new[field])
                for option in old['purchaseOptions']:
                    assert 'state' not in option or 'purchaseOptions' not in request['updateMask']
                    option.setdefault('state', states.get(option['purchaseOptionId'], 'DRAFT'))
            return {}
        match = re.fullmatch(r'/oneTimeProducts/(.+)/purchaseOptions:batchUpdateStates', path)
        if match:
            (kind, target), = body['requests'][0].items()
            for option in self.products[match[1]]['purchaseOptions']:
                if option['purchaseOptionId'] == target['purchaseOptionId']:
                    option['state'] = 'ACTIVE' if kind.startswith('activate') else 'INACTIVE'
            return {}
        raise AssertionError((method, path))


class FakeApple:
    def __init__(self):
        self.iaps, self.calls, self.next = {}, [], 0

    def id(self):
        self.next += 1
        return str(self.next)

    def __call__(self, method, url, body=None, headers=None, form=False):
        parts = urllib.parse.urlsplit(url)
        self.calls.append((method, parts.path))
        argument = dict(urllib.parse.parse_qsl(parts.query)) if method == 'GET' else body
        return copy.deepcopy(getattr(self, method.lower())(parts.path, argument))

    def get(self, path, query):
        if path == '/v1/apps':
            assert query['filter[bundleId]'] == APP
            return {'data': [{'id': 'x', 'attributes': {'bundleId': APP + '.other'}}, {'id': '77', 'attributes': {'bundleId': APP}}]}
        if path == '/v1/apps/77/inAppPurchasesV2':
            # Two pages, as a long list would be.
            data = [{'id': i, 'attributes': x['attributes']} for i, x in self.iaps.items()]
            if 'cursor' in query or len(data) < 2:
                return {'data': data[1:] if 'cursor' in query else data}
            return {'data': data[:1], 'links': {'next': iap.AppStore.API + path + '?cursor=2'}}
        if path == '/v1/territories':
            return {'data': [{'id': 'USA'}, {'id': 'VNM'}]}
        kind, id, what = re.fullmatch(r'/v\d/(\w+)/(\w+)/(\w+)', path).groups()
        if kind == 'inAppPurchaseVersions':
            return {'data': next(v for x in self.iaps.values() for v in x['versions'] if v['id'] == id)['texts']}
        item = self.iaps[id]
        if what == 'versions':
            return {'data': item['versions']}
        if what == 'pricePoints':
            assert query['filter[territory]'] == 'USA'
            return {'data': [{'id': 'p' + p, 'attributes': {'customerPrice': p}} for p in ('0.99', '1.99', '4.99')]}
        if what == 'iapPriceSchedule':
            return {'data': {'id': id}} if item['prices'] else None
        if what == 'manualPrices':
            return {'data': [{'attributes': {}, 'relationships': {'territory': {'data': {'id': p['territory']}},
                                                                  'inAppPurchasePricePoint': {'data': {'id': p['point']}}}} for p in item['prices']],
                    'included': [{'type': 'inAppPurchasePricePoints', 'id': p['point'], 'attributes': {'customerPrice': p['point'][1:]}} for p in item['prices']]}
        if what == 'inAppPurchaseAvailability':
            return None if item['territories'] is None else {'data': {'id': id}}
        if what == 'availableTerritories':
            return {'data': item['territories']}
        raise AssertionError(path)

    def post(self, path, body):
        data, links = body['data'], {k: v['data'] for k, v in body['data'].get('relationships', {}).items()}
        id = self.id()
        if path == '/v2/inAppPurchases':
            assert links['app'] == {'type': 'apps', 'id': '77'}
            self.iaps[id] = {'attributes': dict(data['attributes'], state='MISSING_METADATA'), 'versions': [], 'prices': [], 'territories': None}
        elif path == '/v1/inAppPurchaseVersions':
            versions = self.iaps[links['inAppPurchase']['id']]['versions']
            versions.append({'id': id, 'attributes': {'version': len(versions) + 1, 'state': 'PREPARE_FOR_SUBMISSION'}, 'texts': []})
        elif path == '/v2/inAppPurchaseLocalizations':
            version = next(v for x in self.iaps.values() for v in x['versions'] if v['id'] == links['version']['id'])
            version['texts'].append({'id': id, 'attributes': data['attributes']})
        elif path == '/v1/inAppPurchasePriceSchedules':
            assert links['manualPrices'][0]['id'] == body['included'][0]['id']
            self.iaps[links['inAppPurchase']['id']]['prices'] = [
                {'territory': links['baseTerritory']['id'], 'point': body['included'][0]['relationships']['inAppPurchasePricePoint']['data']['id']}]
        elif path == '/v1/inAppPurchaseAvailabilities':
            self.iaps[links['inAppPurchase']['id']]['territories'] = links['availableTerritories']
        else:
            raise AssertionError(path)
        return {'data': {'id': id, 'attributes': {}}}

    def patch(self, path, body):
        for item in self.iaps.values():
            for version in item['versions']:
                for text in version['texts']:
                    if path == '/v2/inAppPurchaseLocalizations/' + text['id']:
                        text['attributes'].update(body['data']['attributes'])
        return {'data': {'id': body['data']['id']}}


class StoreContract:
    """The same rules for both stores."""

    def setUp(self):
        self.fake = self.Fake()
        self.store = self.Store(APP, self.fake, token='t')

    def sync(self, products, apply=True):
        return iap.sync(self.store, products, apply)

    def writes(self):
        return [c for c in self.fake.calls if c[0] != 'GET' and 'convertRegionPrices' not in c[1]]

    def test_check_only_reads(self):
        result = self.sync([A], apply=False)
        self.assertEqual(('changes', 'product'), (result['status'], result['changes'][0]['field']))
        self.assertEqual([], self.writes())

    def test_create_then_nothing_left(self):
        self.assertEqual('applied', self.sync([A])['status'])
        count = len(self.writes())
        self.assertEqual('same', self.sync([A])['status'])
        self.assertEqual(count, len(self.writes()))

    def test_each_field_is_its_own_change(self):
        self.sync([A])
        new = edit(A, price=Decimal('1.99'), name='New name', active=False)
        result = self.sync([new], apply=False)
        self.assertEqual(['text', 'price', 'sale'], [c['field'] for c in result['changes']])
        self.assertEqual(('$0.99', '$1.99'), (result['changes'][1]['old'], result['changes'][1]['new']))
        self.assertEqual('applied', self.sync([new])['status'])
        self.assertEqual('same', self.sync([new])['status'])
        self.assertEqual('applied', self.sync([A])['status'])

    def test_never_deletes_and_never_creates_an_inactive_product(self):
        b = edit(A, id='pack_b', store_id=APP + '.pack_b')
        self.sync([A, b])
        count = len(self.writes())
        result = self.sync([A, edit(A, id='pack_c', store_id=APP + '.pack_c', active=False)])
        self.assertEqual('same', result['status'])
        self.assertTrue(any(APP + '.pack_b' in note and 'left alone' in note for note in result['notes']))
        self.assertEqual(count, len(self.writes()))
        self.assertFalse([c for c in self.fake.calls if c[0] == 'DELETE' or 'elete' in c[1]])

    def test_one_failing_product_does_not_stop_the_others(self):
        b = edit(A, id='pack_b', store_id=APP + '.pack_b')
        write = self.store.write

        def failing(product, state, fields):
            if product is A:
                raise iap.StoreError('refused')
            write(product, state, fields)
        self.store.write = failing
        result = self.sync([A, b])
        self.assertEqual('error', result['status'])
        self.assertEqual([('refused', False), ('', True)], [(c['error'], c['applied']) for c in result['changes']])


class GoogleTests(StoreContract, unittest.TestCase):
    Fake, Store = FakeGoogle, iap.GooglePlay

    def test_keeps_other_languages_and_countries_taken_off_sale(self):
        self.sync([A])
        raw = self.fake.products[A.store_id]
        raw['listings'].append({'languageCode': 'vi-VN', 'title': 'Goi A', 'description': 'x'})
        raw['purchaseOptions'][0]['regionalPricingAndAvailabilityConfigs'][1]['availability'] = 'NO_LONGER_AVAILABLE'
        self.sync([edit(A, price=Decimal('4.99'), name='New')])
        self.assertEqual({'vi-VN', 'en-US'}, {x['languageCode'] for x in raw['listings']})
        regions = {x['regionCode']: x for x in raw['purchaseOptions'][0]['regionalPricingAndAvailabilityConfigs']}
        self.assertEqual('NO_LONGER_AVAILABLE', regions['VN']['availability'])
        self.assertEqual({'currencyCode': 'USD', 'units': '4', 'nanos': 990000000}, regions['US']['price'])


class AppleTests(StoreContract, unittest.TestCase):
    Fake, Store = FakeApple, iap.AppStore

    def test_approved_text_changes_go_into_a_new_version(self):
        self.sync([A])
        versions = next(iter(self.fake.iaps.values()))['versions']
        versions[0]['attributes']['state'] = 'APPROVED'
        self.assertEqual('applied', self.sync([edit(A, name='New')])['status'])
        self.assertEqual(['Pack A', 'New'], [v['texts'][0]['attributes']['name'] for v in versions])

    def test_unknown_price_point_names_the_nearest(self):
        self.sync([A])
        count = len(self.writes())
        result = self.sync([edit(A, price=Decimal('1.50'), name='New')])
        self.assertIn('nearest: $0.99, $1.99, $4.99', result['changes'][0]['error'])
        self.assertEqual(count, len(self.writes()))

    def test_prices_set_by_hand_are_not_dropped(self):
        self.sync([A])
        next(iter(self.fake.iaps.values()))['prices'].append({'territory': 'VNM', 'point': 'p1.99'})
        result = self.sync([edit(A, price=Decimal('1.99'))])
        self.assertIn('set by hand', result['changes'][0]['error'])


class CsvTests(unittest.TestCase):
    def read(self, rows):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'p.csv')
            with open(path, 'w', encoding='utf-8-sig') as f:
                f.write(HEADER + rows)
            return iap.read_products(path, APP)

    def test_reads_products_and_skips_reward_rows(self):
        products, problems = self.read('pack_a,Consumable,0.99,Pack A,80 Gems,TRUE,Currency,gem,80,1\n,,,,,,Currency,gold,5,1\n')
        self.assertEqual(([A], []), (products, problems))

    def test_reports_every_problem(self):
        _, problems = self.read('Bad-Id,Subscription,0,x,%s,maybe,,,,\nok,Consumable,1.999,Name,d,TRUE,,,,\nok,Consumable,NaN,Name,d,TRUE,,,,\n' % ('y' * 46))
        self.assertEqual(9, len(problems), problems)

    def test_problems_stop_before_any_store(self):
        with tempfile.TemporaryDirectory() as folder:
            path, out = os.path.join(folder, 'p.csv'), os.path.join(folder, 'o.json')
            with open(path, 'w') as f:
                f.write(HEADER)
            self.assertEqual(1, iap.main(['--csv', path, '--app-id', APP, '--json', out], stores=(None, None)))
            with open(out) as f:
                self.assertEqual({}, json.load(f)['stores'])

    def test_version_in_the_csv_path(self):
        with tempfile.TemporaryDirectory() as folder:
            asset = os.path.join(folder, 'Config.asset')
            with open(asset, 'w', newline='') as f:
                f.write('MonoBehaviour:\r\n  oldCurrentVersion: 9\r\n  currentVersion: 1.2.0\r\n  other: 3\r\n')
            self.assertEqual('a/1.2.0/b.csv', iap.resolve_csv('a/{version}/b.csv', '', asset, 'currentVersion'))
            self.assertEqual('a/2.0/b.csv', iap.resolve_csv('a/{version}/b.csv', '2.0', asset, 'currentVersion'))
            self.assertEqual('a/b.csv', iap.resolve_csv('a/b.csv', '2.0', asset, 'currentVersion'))
            for version, file, key in (('', '', 'currentVersion'), ('', asset, 'missing'), ('../x', '', '')):
                with self.assertRaises(ValueError):
                    iap.resolve_csv('a/{version}/b.csv', version, file, key)

    def test_wrong_arguments_stop_before_a_store(self):
        for args in (['--csv', 'missing.csv', '--app-id', APP], ['--csv', __file__, '--app-id', ' '], ['--csv', '{version}.csv', '--app-id', APP]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                iap.main(args, stores=(None, None))


class WorkflowTests(unittest.TestCase):
    """The caller template, the reusable workflow and the script agree on names."""

    @staticmethod
    def load(*path):
        return yaml.safe_load(REPO_ROOT.joinpath(*path).read_text(encoding='utf-8'))

    def test_the_template_calls_the_workflow_with_names_it_has(self):
        called = self.load('.github', 'workflows', 'sync-iap-products.yml')[True]['workflow_call']
        template = self.load('templates', 'consumer-40-sync-iap-products.yml')
        job = template['jobs']['sync']
        self.assertEqual(set(), set(job['with']) - set(called['inputs']))
        self.assertEqual(set(called['secrets']), set(job['secrets']))
        self.assertEqual(set(), {n for n, i in called['inputs'].items() if i['required']} - set(job['with']))
        self.assertTrue(job['uses'].endswith('@' + job['with']['toolkit-ref']))
        self.assertEqual('check', template[True]['workflow_dispatch']['inputs']['mode']['default'])

    def test_a_check_is_the_default_and_a_write_has_an_environment(self):
        workflow = self.load('.github', 'workflows', 'sync-iap-products.yml')
        inputs, job = workflow[True]['workflow_call']['inputs'], workflow['jobs']['sync']
        self.assertEqual(('check', 'production'), (inputs['mode']['default'], inputs['apply-environment']['default']))
        self.assertIn("inputs.mode == 'apply' && inputs.apply-environment", job['environment'])
        self.assertFalse(job['concurrency']['cancel-in-progress'])
        self.assertEqual([], [step['name'] for step in job['steps'] if 'secrets.' in step.get('run', '')])


@unittest.skipUnless(shutil.which('openssl'), 'needs openssl')
class TokenTests(unittest.TestCase):
    def test_signatures_verify(self):
        for alg, args in (('RS256', ['-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048']),
                          ('ES256', ['-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256'])):
            key = subprocess.run(['openssl', 'genpkey'] + args, capture_output=True, check=True).stdout.decode()
            for _ in range(8):   # the two ES256 numbers change their length
                self.verify(alg, key, iap.jwt({'alg': alg}, {'a': 1}, key))

    def test_team_and_individual_app_store_keys(self):
        key = subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256'], capture_output=True, check=True).stdout.decode()
        for issuer, expected in (('issuer-1', {'iss': 'issuer-1'}), ('', {'sub': 'user'})):
            values = {'APP_STORE_CONNECT_KEY_ID': 'k', 'APP_STORE_CONNECT_PRIVATE_KEY': key, 'APP_STORE_CONNECT_ISSUER_ID': issuer}
            with mock.patch.dict(os.environ, values):
                body = iap.AppStore.sign_in().split('.')[1]
            claims = json.loads(iap.base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))
            self.assertEqual(expected, {k: v for k, v in claims.items() if k in ('iss', 'sub')})

    def verify(self, alg, key, token):
        text, signature = token.rsplit('.', 1)
        raw = iap.base64.urlsafe_b64decode(signature + '==')
        if alg == 'ES256':
            self.assertEqual(64, len(raw))
            raw = self.der(raw)
        with tempfile.TemporaryDirectory() as folder:
            public, signed = os.path.join(folder, 'pub'), os.path.join(folder, 'sig')
            subprocess.run(['openssl', 'pkey', '-pubout', '-out', public], input=key.encode(), check=True, capture_output=True)
            with open(signed, 'wb') as f:
                f.write(raw)
            check = subprocess.run(['openssl', 'dgst', '-sha256', '-verify', public, '-signature', signed], input=text.encode(), capture_output=True)
            self.assertEqual(0, check.returncode, (alg, check.stderr))

    @staticmethod
    def der(raw):
        out = b''
        for part in (raw[:32], raw[32:]):
            part = part.lstrip(b'\0')
            part = b'\0' + part if part[0] & 0x80 else part
            out += b'\x02' + bytes([len(part)]) + part
        return b'\x30' + bytes([len(out)]) + out


if __name__ == '__main__':
    unittest.main()
