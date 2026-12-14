#!/usr/bin/env python3
"""Compare the in-app products of a project's CSV with Google Play and the App Store, and optionally update the stores.

The CSV is the only source. `check` (default) reads only. `apply` creates and updates products, but never deletes one:
a store product the CSV does not have is only reported. Run by .github/workflows/sync-iap-products.yml.

Needs Python 3.8+ and the openssl command, no packages. Keys come from the environment and are never printed:
  GOOGLE_PLAY_SERVICE_ACCOUNT_JSON
  APP_STORE_CONNECT_KEY_ID, APP_STORE_CONNECT_PRIVATE_KEY (.p8 text, or Base64 of it)
  APP_STORE_CONNECT_ISSUER_ID (team keys only; an individual key has none)

Guide: docs/IAP_PRODUCTS.md
"""
import argparse
import base64
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

LOCALE = 'en-US'


class StoreError(Exception):
    """A store refused a request, or something has to be done by hand first. The message is safe to print."""


# ---------------------------------------------------------------- products (CSV)

@dataclass(frozen=True)
class Product:
    id: str
    store_id: str
    price: Decimal
    name: str
    description: str
    active: bool


def resolve_csv(path, version='', version_file='', version_key=''):
    """The CSV path with `{version}` filled in: the given version, else the `version_key:` line of `version_file`."""
    if '{version}' not in path:
        return path
    if not version and version_file:
        with open(version_file, encoding='utf-8-sig') as f:
            match = re.search(r'^\s*%s:[ \t]*(\S+)' % re.escape(version_key), f.read(), re.MULTILINE)
        version = match.group(1).strip('"\'') if match else ''
    if not re.fullmatch(r'[\w.-]+', version):
        raise ValueError('no valid version for %s (version "%s", file "%s", key "%s")' % (path, version, version_file, version_key))
    return path.replace('{version}', version)


def read_products(path, app_id):
    """The products of the CSV and the problems that stop a sync. Rows without an Id are extra rewards of the product above."""
    with open(path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))

    products, problems, seen = [], [], set()
    for row in rows:
        pid = (row.get('Id') or '').strip()
        if not pid:
            continue

        def bad(text):
            problems.append('%s: %s' % (pid, text))

        store_id = '%s.%s' % (app_id, pid)
        name, description = (row.get('Name') or '').strip(), (row.get('Description') or '').strip()
        active = (row.get('Active') or '').strip().upper()
        try:
            price = Decimal((row.get('PriceUsd') or '').strip())
        except InvalidOperation:
            price = Decimal(0)

        if pid in seen:
            bad('the Id is used twice')
        if not re.fullmatch(r'[a-z0-9][a-z0-9_]*', pid):
            bad('the Id may only have a-z, 0-9 and _')
        if len(store_id) > 100:
            bad('the store id is longer than 100 characters')
        if (row.get('Type') or '').strip() != 'Consumable':
            bad('only Consumable products are synced')
        if not price.is_finite() or price <= 0 or price != price.quantize(Decimal('0.01')):
            bad('PriceUsd must be above 0 with at most 2 decimals')
        if not 2 <= len(name) <= 30:
            bad('Name must have 2 to 30 characters (App Store limit)')
        if not 1 <= len(description) <= 45:
            bad('Description must have 1 to 45 characters (App Store limit)')
        if active not in ('TRUE', 'FALSE'):
            bad('Active must be TRUE or FALSE')
        seen.add(pid)
        products.append(Product(pid, store_id, price, name, description, active == 'TRUE'))

    if not products:
        problems.append('the CSV has no products')
    return products, problems


# ---------------------------------------------------------------- http and tokens

def http(method, url, body=None, headers=None, form=False):
    """JSON request. Returns None for 404, raises StoreError for any other failure."""
    data, headers = None, dict(headers or {})
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'

    path = urllib.parse.urlsplit(url).path
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=60) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            # 429 was not processed. A 5xx may have been, so only reads are repeated.
            if attempt < 3 and (e.code == 429 or (e.code >= 500 and method == 'GET')):
                time.sleep(5 * 2 ** attempt)
                continue
            raise StoreError('%s %s: HTTP %d %s' % (method, path, e.code, error_text(e.read()))) from None
        except OSError as e:   # URLError, time-outs, dropped connections
            raise StoreError('%s %s: %s' % (method, path, getattr(e, 'reason', e))) from None


def error_text(raw):
    """The message of a Google or Apple error body."""
    try:
        body = json.loads(raw)
        if 'errors' in body:
            return '; '.join('%s %s' % (e.get('title', ''), e.get('detail', '')) for e in body['errors'])
        error = body.get('error')
        return error.get('message', '') if isinstance(error, dict) else body.get('error_description') or str(error)
    except (ValueError, AttributeError, TypeError):
        return raw[:200].decode('utf-8', 'replace')


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def ecdsa_der_to_raw(der):
    """openssl signs ES256 as DER; a JWT wants the two 32-byte numbers one after the other."""
    i, out = 2, b''
    for _ in range(2):
        size = der[i + 1]
        out += der[i + 2:i + 2 + size].lstrip(b'\0').rjust(32, b'\0')
        i += 2 + size
    return out


def jwt(header, claims, private_key):
    text = '%s.%s' % (b64url(json.dumps(header).encode()), b64url(json.dumps(claims).encode()))
    fd, path = tempfile.mkstemp()   # readable by this user only
    try:
        with os.fdopen(fd, 'w', newline='\n') as f:
            f.write(private_key.strip() + '\n')
        run = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', path], input=text.encode(), capture_output=True)
    finally:
        os.remove(path)
    if run.returncode != 0:
        raise StoreError('openssl could not sign with the private key: is the secret complete?')
    signature = ecdsa_der_to_raw(run.stdout) if header['alg'] == 'ES256' else run.stdout
    return '%s.%s' % (text, b64url(signature))


def env(name):
    value = os.environ.get(name, '').strip()
    if not value:
        raise StoreError('the secret %s is not set' % name)
    return value


def pem(value):
    if 'BEGIN' in value:
        return value
    try:
        return base64.b64decode(value).decode()
    except ValueError:
        raise StoreError('the private key is neither .p8 text nor Base64') from None


# ---------------------------------------------------------------- the diff, shared by both stores

@dataclass
class Change:
    """One difference. `field` is product, text, price or sale."""
    product: str
    field: str
    old: str
    new: str
    applied: bool = False
    error: str = ''


def money(price):
    return '$%.2f' % price


def diff(product, state):
    """Differences between the CSV and the store. `state` is None when the store does not have the product."""
    if state is None:
        if not product.active:
            return []   # never sold: do not create it
        return [Change(product.id, 'product', 'missing', '%s, "%s"' % (money(product.price), product.name))]

    changes = []
    if (state['name'], state['description']) != (product.name, product.description):
        changes.append(Change(product.id, 'text', '%s / %s' % (state['name'], state['description']),
                              '%s / %s' % (product.name, product.description)))
    if state['price'] != product.price:
        changes.append(Change(product.id, 'price', money(state['price']) if state['price'] is not None else 'none', money(product.price)))
    if state['active'] != product.active:
        changes.append(Change(product.id, 'sale', 'on sale' if state['active'] else 'not on sale', 'on sale' if product.active else 'not on sale'))
    return changes


def sync(store, products, apply):
    """Reads the store, works out the changes and, with `apply`, writes them and reads the store again."""
    states = store.read(products)
    result = {'status': 'same', 'changes': [], 'notes': store.notes(products, states)}
    changes = []
    for product in products:
        todo = diff(product, states.get(product.store_id))
        changes += todo
        if not apply or not todo:
            continue
        try:
            store.write(product, states.get(product.store_id), {change.field for change in todo})
            for change in todo:
                change.applied = True
        except StoreError as e:
            for change in todo:
                change.error = str(e)

    result['changes'] = [vars(change) for change in changes]
    if any(change.error for change in changes):
        result['status'] = 'error'
    elif changes:
        result['status'] = 'changes'
        if apply:
            after = store.read(products)
            left = [change for product in products for change in diff(product, after.get(product.store_id))]
            result['status'] = 'error' if left else 'applied'
            result['notes'] = store.notes(products, after)
            result['notes'] += ['%s: the %s is still "%s" after writing. Run check again in a few minutes.' % (c.product, c.field, c.old) for c in left]
    return result


# ---------------------------------------------------------------- Google Play

class GooglePlay:
    NAME = 'Google Play'
    API = 'https://androidpublisher.googleapis.com/androidpublisher/v3/applications/'

    def __init__(self, app_id, request=http, token=None):
        self.app_id, self.request = app_id, request
        self.headers = {'Authorization': 'Bearer ' + (token or self.sign_in())}

    def sign_in(self):
        try:
            account = json.loads(env('GOOGLE_PLAY_SERVICE_ACCOUNT_JSON'))
            key, email = account['private_key'], account['client_email']
        except (ValueError, KeyError, TypeError):
            raise StoreError('GOOGLE_PLAY_SERVICE_ACCOUNT_JSON is not a service account key') from None
        now, url = int(time.time()), 'https://oauth2.googleapis.com/token'
        claims = {'iss': email, 'scope': 'https://www.googleapis.com/auth/androidpublisher', 'aud': url, 'iat': now, 'exp': now + 3600}
        assertion = jwt({'alg': 'RS256', 'typ': 'JWT'}, claims, key)
        answer = self.request('POST', url, {'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion': assertion}, form=True)
        if not answer:
            raise StoreError('Google did not give an access token')
        return answer['access_token']

    def call(self, method, path, body=None):
        answer = self.request(method, self.API + self.app_id + path, body, self.headers)
        if answer is None:
            raise StoreError('Google Play does not know %s (or the service account has no access to it)' % self.app_id)
        return answer

    def read(self, products):
        states, page = {}, ''
        while True:
            answer = self.call('GET', '/oneTimeProducts?pageSize=100' + ('&pageToken=' + urllib.parse.quote(page) if page else ''))
            for raw in answer.get('oneTimeProducts', []):
                states[raw['productId']] = self.state(raw)
            page = answer.get('nextPageToken')
            if not page:
                return states

    @staticmethod
    def option(raw):
        """The "buy" purchase option the game sells: the one older billing flows see, else the first."""
        options = [o for o in raw.get('purchaseOptions', []) if 'buyOption' in o]
        return next((o for o in options if o['buyOption'].get('legacyCompatible')), options[0] if options else None)

    def state(self, raw):
        listing = next((x for x in raw.get('listings', []) if x['languageCode'] == LOCALE), {})
        option = self.option(raw) or {}
        usa = next((x for x in option.get('regionalPricingAndAvailabilityConfigs', []) if x['regionCode'] == 'US'), {})
        return {'name': listing.get('title', ''), 'description': listing.get('description', ''),
                'price': self.from_money(usa.get('price')), 'active': option.get('state') == 'ACTIVE', 'raw': raw}

    @staticmethod
    def from_money(value):
        return None if not value else Decimal(value.get('units') or 0) + Decimal(value.get('nanos') or 0) / 10 ** 9

    @staticmethod
    def to_money(price):
        return {'currencyCode': 'USD', 'units': str(int(price)), 'nanos': int((price - int(price)) * 10 ** 9)}

    def notes(self, products, states):
        known = {product.store_id for product in products}
        return ['%s is on Google Play but not in the CSV; left alone' % i for i in sorted(states) if i not in known]

    def convert(self, product):
        """The price in every country, by Google's own exchange rates, taxes and price patterns."""
        return self.call('POST', '/pricing:convertRegionPrices', {'price': self.to_money(product.price)})

    def write(self, product, state, fields):
        raw = state['raw'] if state else {}
        option = self.option(raw)
        version = raw.get('regionsVersion')
        body = {'packageName': self.app_id, 'productId': product.store_id}
        mask = []

        if fields & {'product', 'text'}:
            mask.append('listings')
            body['listings'] = [x for x in raw.get('listings', []) if x['languageCode'] != LOCALE]
            body['listings'].append({'languageCode': LOCALE, 'title': product.name, 'description': product.description})

        if fields & {'product', 'price'}:
            mask.append('purchaseOptions')
            prices = self.convert(product)
            version, other = prices['regionVersion'], prices['convertedOtherRegionsPrice']
            if option is None:
                option = {'purchaseOptionId': 'buy', 'buyOption': {'legacyCompatible': True}}
            # A country taken off sale by hand stays off.
            old = {x['regionCode']: x.get('availability') for x in option.get('regionalPricingAndAvailabilityConfigs', [])}
            priced = dict(option,
                          regionalPricingAndAvailabilityConfigs=[
                              {'regionCode': region, 'price': value['price'], 'availability': old.get(region) or 'AVAILABLE'}
                              for region, value in sorted(prices['convertedRegionPrices'].items())],
                          newRegionsConfig={'usdPrice': other['usdPrice'], 'eurPrice': other['eurPrice'],
                                            'availability': option.get('newRegionsConfig', {}).get('availability') or 'AVAILABLE'})
            options = [o for o in raw.get('purchaseOptions', []) if o is not option] + [priced]
            body['purchaseOptions'] = [{k: v for k, v in o.items() if k != 'state'} for o in options]   # state is output only

        if mask:
            version = version or self.convert(product)['regionVersion']
            self.call('POST', '/oneTimeProducts:batchUpdate', {'requests': [{
                'oneTimeProduct': body, 'updateMask': ','.join(mask), 'regionsVersion': {'version': version['version']}, 'allowMissing': state is None}]})

        if fields & {'product', 'sale'}:
            if option is None:
                raise StoreError('the product has no "buy" purchase option')
            target = {'packageName': self.app_id, 'productId': product.store_id, 'purchaseOptionId': option['purchaseOptionId']}
            self.call('POST', '/oneTimeProducts/%s/purchaseOptions:batchUpdateStates' % product.store_id,
                      {'requests': [{('activate' if product.active else 'deactivate') + 'PurchaseOptionRequest': target}]})


# ---------------------------------------------------------------- App Store

class AppStore:
    NAME = 'App Store'
    API = 'https://api.appstoreconnect.apple.com'
    EDITABLE = ('PREPARE_FOR_SUBMISSION', 'REJECTED', 'DEVELOPER_REJECTED')

    def __init__(self, app_id, request=http, token=None):
        self.app_id, self.request = app_id, request
        self.headers = {'Authorization': 'Bearer ' + (token or self.sign_in())}
        self.apple_id = self.territories = None

    @staticmethod
    def sign_in():
        now = int(time.time())
        claims = {'iat': now, 'exp': now + 1100, 'aud': 'appstoreconnect-v1'}
        issuer = os.environ.get('APP_STORE_CONNECT_ISSUER_ID', '').strip()
        claims.update({'iss': issuer} if issuer else {'sub': 'user'})   # team key / individual key
        return jwt({'alg': 'ES256', 'kid': env('APP_STORE_CONNECT_KEY_ID'), 'typ': 'JWT'}, claims, pem(env('APP_STORE_CONNECT_PRIVATE_KEY')))

    def get(self, path, query=None):
        """One resource, or every page of a list. None when it does not exist."""
        url, result = self.API + path + ('?' + urllib.parse.urlencode(query) if query else ''), None
        while url:
            page = self.request('GET', url, None, self.headers)
            if page is None:
                return None
            if result is None:
                result = page
            else:
                result['data'] += page['data']
                result['included'] = result.get('included', []) + page.get('included', [])
            url = page.get('links', {}).get('next') if isinstance(page.get('data'), list) else None
        return result

    def all(self, path, limit=200, **query):
        return (self.get(path, dict(query, limit=limit)) or {'data': []})['data']

    def send(self, method, path, kind, attributes=None, relationships=None, included=None, id=None):
        data = {'type': kind}
        if id:
            data['id'] = id
        if attributes:
            data['attributes'] = attributes
        if relationships:
            data['relationships'] = {name: {'data': value} for name, value in relationships.items()}
        body = {'data': data}
        if included:
            body['included'] = included
        answer = self.request(method, self.API + path, body, self.headers)
        if answer is None:
            raise StoreError('%s %s: not found' % (method, path))
        return answer['data']

    @staticmethod
    def ref(kind, id):
        return {'type': kind, 'id': id}

    def read(self, products):
        if self.apple_id is None:
            apps = [a for a in self.all('/v1/apps', **{'filter[bundleId]': self.app_id}) if a['attributes']['bundleId'] == self.app_id]
            if not apps:
                raise StoreError('App Store Connect has no app %s (or the API key has no access to it)' % self.app_id)
            self.apple_id = apps[0]['id']

        wanted, states = {product.store_id for product in products}, {}
        for iap in self.all('/v1/apps/%s/inAppPurchasesV2' % self.apple_id):
            attributes = iap['attributes']
            states[attributes['productId']] = self.state(iap) if attributes['productId'] in wanted else {'review': attributes.get('state')}
        return states

    def state(self, iap):
        id = iap['id']
        version, text = self.text(id)
        price, other_prices = self.price(id)
        availability = self.get('/v2/inAppPurchases/%s/inAppPurchaseAvailability' % id)
        countries = []
        if availability and availability.get('data'):
            countries = self.all('/v1/inAppPurchaseAvailabilities/%s/availableTerritories' % availability['data']['id'])
        attributes = text['attributes'] if text else {}
        return {'name': attributes.get('name', ''), 'description': attributes.get('description') or '', 'price': price, 'active': bool(countries),
                'id': id, 'review': iap['attributes'].get('state'), 'version': version, 'text': text, 'other_prices': other_prices}

    def text(self, id):
        """The newest version of the product's metadata and its en-US text."""
        versions = self.all('/v2/inAppPurchases/%s/versions' % id)
        if not versions:
            return None, None
        version = max(versions, key=lambda v: v['attributes'].get('version') or 0)
        return version, self.text_of(version)

    def text_of(self, version):
        texts = self.all('/v1/inAppPurchaseVersions/%s/localizations' % version['id'])
        return next((t for t in texts if t['attributes']['locale'] == LOCALE), None)

    def price(self, id):
        """Today's USA price, and whether prices were set by hand that a new schedule would drop."""
        schedule = self.get('/v2/inAppPurchases/%s/iapPriceSchedule' % id)
        if not schedule or not schedule.get('data'):
            return None, False
        prices = self.get('/v1/inAppPurchasePriceSchedules/%s/manualPrices' % schedule['data']['id'],
                          {'limit': 200, 'include': 'inAppPurchasePricePoint,territory'}) or {'data': []}
        points = {x['id']: x for x in prices.get('included', []) if x['type'] == 'inAppPurchasePricePoints'}
        today, current, other = date.today().isoformat(), None, False
        for item in prices['data']:
            start, end = item['attributes'].get('startDate'), item['attributes'].get('endDate')
            if end and end <= today:
                continue
            usa = item['relationships']['territory']['data']['id'] == 'USA'
            if usa and (not start or start <= today):
                current = Decimal(points[item['relationships']['inAppPurchasePricePoint']['data']['id']]['attributes']['customerPrice'])
            else:
                other = True
        return current, other

    def notes(self, products, states):
        known = {product.store_id: product for product in products}
        notes = ['%s is on the App Store but not in the CSV; left alone' % i for i in sorted(states) if i not in known]
        for store_id, state in sorted(states.items()):
            if store_id not in known:
                continue
            if state['review'] == 'MISSING_METADATA':
                notes.append('%s: MISSING_METADATA. Usually the review screenshot, added by hand in App Store Connect' % known[store_id].id)
            elif state['review'] != 'APPROVED':
                notes.append('%s: %s' % (known[store_id].id, state['review']))
        return notes

    def write(self, product, state, fields):
        if 'price' in fields and state['other_prices']:
            raise StoreError('prices were set by hand for other countries or a later date; a new price would drop them. Change it in App Store Connect')

        if state is None:
            iap = self.send('POST', '/v2/inAppPurchases', 'inAppPurchases',
                            {'name': product.id, 'productId': product.store_id, 'inAppPurchaseType': 'CONSUMABLE'}, {'app': self.ref('apps', self.apple_id)})
            version, text = self.text(iap['id'])
            state, fields = {'id': iap['id'], 'version': version, 'text': text}, {'text', 'price', 'sale'}

        iap = self.ref('inAppPurchases', state['id'])
        point = self.price_point(product, state) if 'price' in fields else None   # first: an unknown price stops the product
        if 'text' in fields:
            self.write_text(product, state)
        if 'price' in fields:
            self.send('POST', '/v1/inAppPurchasePriceSchedules', 'inAppPurchasePriceSchedules', None,
                      {'inAppPurchase': iap, 'baseTerritory': self.ref('territories', 'USA'), 'manualPrices': [self.ref('inAppPurchasePrices', '${usa}')]},
                      [{'type': 'inAppPurchasePrices', 'id': '${usa}', 'attributes': {'startDate': None, 'endDate': None},
                        'relationships': {'inAppPurchaseV2': {'data': iap}, 'inAppPurchasePricePoint': {'data': self.ref('inAppPurchasePricePoints', point)}}}])
        if 'sale' in fields:
            if self.territories is None:
                self.territories = [self.ref('territories', t['id']) for t in self.all('/v1/territories')]
            self.send('POST', '/v1/inAppPurchaseAvailabilities', 'inAppPurchaseAvailabilities', {'availableInNewTerritories': product.active},
                      {'inAppPurchase': iap, 'availableTerritories': self.territories if product.active else []})

    def price_point(self, product, state):
        points = self.all('/v2/inAppPurchases/%s/pricePoints' % state['id'], 8000, **{'filter[territory]': 'USA'})
        prices = {Decimal(p['attributes']['customerPrice']): p['id'] for p in points}
        if product.price not in prices:
            near = sorted(sorted(prices, key=lambda p: abs(p - product.price))[:3])
            raise StoreError('the App Store has no USA price %s; nearest: %s' % (money(product.price), ', '.join(money(p) for p in near)))
        return prices[product.price]

    def write_text(self, product, state):
        version, text = state['version'], state['text']
        # Approved texts are not edited in place: the change goes into a new version, which Apple reviews.
        if version is None or version['attributes'].get('state') not in self.EDITABLE:
            version = self.send('POST', '/v1/inAppPurchaseVersions', 'inAppPurchaseVersions', None, {'inAppPurchase': self.ref('inAppPurchases', state['id'])})
            text = self.text_of(version)   # a new version may start as a copy of the last one

        values = {'name': product.name, 'description': product.description}
        if text:
            self.send('PATCH', '/v2/inAppPurchaseLocalizations/' + text['id'], 'inAppPurchaseLocalizations', values, id=text['id'])
        else:
            self.send('POST', '/v2/inAppPurchaseLocalizations', 'inAppPurchaseLocalizations', dict(values, locale=LOCALE),
                      {'version': self.ref('inAppPurchaseVersions', version['id'])})


# ---------------------------------------------------------------- report

def markdown(report):
    def cell(text):
        return str(text).replace('|', '\\|').replace('\n', ' ')

    lines = ['# IAP products: %s' % report['mode'], '', '`%s`, %s' % (report['appId'], report['csv']), '']
    if report['problems']:
        lines += ['## CSV problems (no store was contacted)', ''] + ['- ' + p for p in report['problems']] + ['']
    for name, store in report['stores'].items():
        lines += ['## %s: %s' % (name, store['status']), '']
        if store.get('error'):
            lines += ['**%s**' % store['error'], '']
        if store['changes']:
            lines += ['| Product | What | On the store | CSV | Result |', '|---|---|---|---|---|']
            for c in store['changes']:
                result = c['error'] or ('written' if c['applied'] else 'not written')
                what = '**PRICE**' if c['field'] == 'price' else c['field']
                lines.append('| %s |' % ' | '.join(cell(x) for x in (c['product'], what, c['old'], c['new'], result)))
            lines.append('')
        if store['notes']:
            lines += ['- ' + cell(n) for n in store['notes']] + ['']
    return '\n'.join(lines)


def main(argv=None, stores=(GooglePlay, AppStore)):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--csv', required=True, help='product CSV; {version} in the path is filled in from the next options')
    parser.add_argument('--version', default='', help='value for {version}')
    parser.add_argument('--version-file', default='', help='file with the active version, read when --version is empty')
    parser.add_argument('--version-key', default='currentBlueprintVersion', help='key of the active version in --version-file')
    parser.add_argument('--app-id', required=True, help='Android package name / iOS bundle id')
    parser.add_argument('--store', choices=('both', 'google', 'apple'), default='both')
    parser.add_argument('--mode', choices=('check', 'apply'), default='check')
    parser.add_argument('--json', help='write the result to this file')
    parser.add_argument('--summary', help='append the result as Markdown to this file')
    args = parser.parse_args(argv)
    if not args.app_id.strip():
        parser.error('--app-id is empty')
    try:
        args.csv = resolve_csv(args.csv, args.version.strip(), args.version_file, args.version_key)
        if not os.path.isfile(args.csv):
            raise ValueError('%s does not exist' % args.csv)
    except (OSError, ValueError) as e:
        parser.error(str(e))

    products, problems = read_products(args.csv, args.app_id)
    report = {'mode': args.mode, 'appId': args.app_id, 'csv': args.csv, 'problems': problems, 'stores': {}}
    if not problems:
        for key, store in zip(('google', 'apple'), stores):
            if args.store not in ('both', key):
                continue
            try:
                result = sync(store(args.app_id), products, args.mode == 'apply')
            except StoreError as e:
                result = {'status': 'error', 'error': str(e), 'changes': [], 'notes': []}
            report['stores'][store.NAME] = result

    text = markdown(report)
    print(text)
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as f:
            json.dump(report, f, indent=2)
    if args.summary:
        with open(args.summary, 'a', encoding='utf-8') as f:
            f.write(text + '\n')
    return 1 if problems or any(s['status'] == 'error' for s in report['stores'].values()) else 0


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
