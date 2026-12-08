"""Confirm one per-language verdict for a candidate layout from station evidence.

The review is deliberately recorded as an immutable conclusion.  Retries, a
fresh review identifier for the same language, and feedback that is entered
after the conclusion are all answered from the stored snapshot.  Only an
unreadable report can still stop delivery immediately; that is enforced by the
live decision path rather than by rewriting a confirmed conclusion.
"""
from hashlib import blake2s
import json

from ..codec import encode
from ..errors import ServiceError
from . import editions, strategy


def _first(data, names, label, required=True):
    for name in names:
        if name in data and data[name] is not None:
            value = data[name]
            if isinstance(value, str):
                return editions.identifier(value, label)
            return value
    if required:
        raise ValueError(f'{label} is required')
    return None


def _number(data, names, label, minimum=0, maximum=2**31 - 1, default=None):
    value = _first(data, names, label, required=False)
    if value is None:
        if default is not None:
            return default
        raise ValueError(f'{label} is required')
    return editions.integer(value, label, minimum, maximum)


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS locale_review(
        review TEXT PRIMARY KEY, scope TEXT NOT NULL, locale TEXT NOT NULL,
        edition INTEGER NOT NULL REFERENCES edition(number),
        epoch INTEGER NOT NULL REFERENCES transition(epoch),
        candidate TEXT NOT NULL, at INTEGER NOT NULL, result TEXT NOT NULL
    )''')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS locale_review_once '
               'ON locale_review(scope,locale,epoch)')
    db.execute('CREATE INDEX IF NOT EXISTS receipts_by_locale '
               'ON dispatch_receipt(scope,segment,epoch,at)')


def _derived_identifier(scope, locale, epoch):
    digest = blake2s(f'{scope}:{locale}:{epoch}'.encode(), digest_size=8).hexdigest()
    return f'locale-review-{digest}'


def parse(db, data):
    scope = _first(data, ('scope', 'surface'), 'scope')
    locale = _first(data, ('locale', 'segment', 'language'), 'locale')
    at = _number(data, ('at', 'as_of', 'until'), 'at')
    active = editions.active(db)
    epoch = _number(data, ('epoch',), 'epoch', default=active['epoch'])
    row = db.execute('SELECT * FROM transition WHERE epoch=?', (epoch,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_epoch', 'The requested publication epoch has not existed')
    edition = editions.get(db, row['edition'])
    if at < row['event_time']:
        raise ServiceError(409, 'request_before_head', 'The request predates the publication epoch')
    since = _number(data, ('since', 'from'), 'since', default=row['event_time'])
    if since > at:
        raise ValueError('since must not follow at')
    candidate = _first(data, ('candidate', 'layout', 'item', 'menu'), 'candidate', required=False)
    review = _first(data, ('review', 'review_id', 'receipt', 'key'), 'review', required=False)
    review = review or _derived_identifier(scope, locale, epoch)
    min_sample = _number(data, ('min_sample',), 'min_sample', 1, 500,
                         default=edition['settings']['min_sample'])
    return {'review': review, 'scope': scope, 'locale': locale, 'at': at, 'epoch': epoch,
            'since': since, 'candidate': candidate, 'min_sample': min_sample, 'edition': edition}


def _candidate(edition, request, rows):
    """Use the explicit candidate, else the most-exposed alternative layout."""
    baseline = edition['baseline']
    entries = edition['entries']
    if request['candidate']:
        if request['candidate'] not in entries:
            raise ValueError('candidate must identify a layout in the reviewed edition')
        return request['candidate']
    counts = {}
    for row in rows:
        if row['item'] != baseline:
            counts[row['item']] = counts.get(row['item'], 0) + 1
    if counts:
        return sorted(counts, key=lambda key: (-counts[key], key))[0]
    supporting = [key for key, item in sorted(entries.items())
                  if key != baseline and request['locale'] in item['locales']]
    if not supporting:
        raise ServiceError(409, 'no_candidate_layout', 'The edition has no candidate for this language')
    return supporting[0]


def _station_record(name, rows, candidate, labels):
    menu_counts = {}
    latest = None
    for row in rows:
        menu_counts[row['item']] = menu_counts.get(row['item'], 0) + 1
        order = (row['at'], row['seq'])
        if latest is None or order > (latest['at'], latest['seq']):
            latest = row
    exposed = [row for row in rows if row['item'] == candidate]
    counts = {label: 0 for label in labels}
    pending = 0
    evidence = []
    for row in exposed:
        label = row['label']
        if label is None:
            pending += 1
            continue
        counts[label] = counts.get(label, 0) + 1
        evidence.append({'receipt': row['receipt'], 'at': row['at'], 'label': label,
                         'outcome_at': row['outcome_at'], 'received': row['received']})
    labeled = sum(counts.values())
    record = {
        'station': name,
        'boot_menu': latest['item'],
        'menus': dict(sorted(menu_counts.items())),
        'exposures': len(exposed),
        'labeled': labeled,
        'pending': pending,
        'counts': counts,
        'loopback_ratio': (counts['looped_back'] / labeled) if labeled else None,
        'response_rate': (labeled / len(exposed)) if exposed else None,
        'evidence': evidence,
    }
    return record


def _conclusion(stations, candidate, baseline, min_sample, labels):
    exposed = [station for station in stations if station['exposures']]
    total_counts = {label: sum(station['counts'][label] for station in exposed) for label in labels}
    total_exposures = sum(station['exposures'] for station in exposed)
    total_labeled = sum(station['labeled'] for station in exposed)
    total_pending = sum(station['pending'] for station in exposed)
    failing = [station for station in exposed
               if station['labeled'] >= min_sample
               and station['counts']['looped_back'] * 3 >= station['labeled']]
    unreadable = [station for station in exposed if station['counts']['screen_unreadable']]
    if unreadable:
        decision, reason = 'stop_locale', 'unreadable_screen'
        stop_stations = sorted(station['station'] for station in exposed)
    elif failing:
        if len(failing) == 1:
            decision, reason = 'stop_station', 'navigation_loop'
            stop_stations = sorted(station['station'] for station in failing)
        else:
            decision, reason = 'stop_locale', 'navigation_loop'
            stop_stations = sorted(station['station'] for station in exposed)
    elif total_labeled >= min_sample:
        decision, reason = 'continue', 'no_loopback_evidence'
        stop_stations = []
    else:
        decision, reason = 'insufficient_evidence', 'sample_below_minimum'
        stop_stations = []
    kept = sorted(station['station'] for station in exposed if station['station'] not in stop_stations)
    detail = {
        'decision': decision,
        'reason': reason,
        'candidate': candidate,
        'baseline': baseline,
        'stop_locale': decision == 'stop_locale',
        'stop_stations': stop_stations,
        'kept_stations': kept,
        'stations': sorted(station['station'] for station in exposed),
        'failing_stations': sorted(station['station'] for station in failing),
        'min_sample': min_sample,
        'loopback_threshold': 'one_third',
        'boot_menus': {station['station']: station['boot_menu'] for station in stations},
        'loopbacks': {station['station']: station['counts']['looped_back'] for station in stations},
        'totals': {'exposures': total_exposures, 'labeled': total_labeled,
                   'pending': total_pending, 'counts': total_counts},
    }
    return decision, reason, detail


def run(db, data, policy=strategy):
    request = parse(db, data)
    previous = db.execute('SELECT * FROM locale_review WHERE review=?', (request['review'],)).fetchone()
    if previous is not None:
        if (previous['scope'], previous['locale'], previous['epoch']) != (
                request['scope'], request['locale'], request['epoch']):
            raise ServiceError(409, 'review_collision', 'Review identifier was already used')
        return {**json.loads(previous['result']), 'reused': True,
                'requested_review': request['review']}
    # A confirmed conclusion is unique per language and publication epoch.  A
    # retry with a new identifier must read that conclusion, never create a
    # second one that could disagree with it.
    previous = db.execute('SELECT * FROM locale_review WHERE scope=? AND locale=? AND epoch=?',
                          (request['scope'], request['locale'], request['epoch'])).fetchone()
    if previous is not None:
        return {**json.loads(previous['result']), 'reused': True,
                'requested_review': request['review'], 'confirmed': True}

    edition = request['edition']
    # Evidence is frozen at the conclusion time.  Records whose receipt was
    # ingested after `at` are not read into this snapshot, so a late ordinary
    # feedback record cannot rewrite an already-confirmed conclusion.
    rows = db.execute('''SELECT r.seq,r.receipt,r.station,r.item,r.segment,r.at,
            o.event,o.label,o.at AS outcome_at,o.received
        FROM dispatch_receipt r
        LEFT JOIN outcome o ON r.receipt=o.receipt AND o.received<=?
        WHERE r.scope=? AND r.epoch=? AND r.segment=? AND r.at BETWEEN ? AND ?
          AND r.item IS NOT NULL
        ORDER BY r.at,r.seq''', (request['at'], request['scope'], request['epoch'],
                                 request['locale'], request['since'], request['at'])).fetchall()
    candidate = _candidate(edition, request, rows)
    baseline = edition['baseline']
    labels = policy.LABELS
    grouped = {}
    for row in rows:
        grouped.setdefault(row['station'] or 'unknown', []).append(row)
    stations = [_station_record(name, items, candidate, labels)
                for name, items in sorted(grouped.items())]
    decision, reason, detail = _conclusion(stations, candidate, baseline,
                                           request['min_sample'], labels)
    loopback_evidence = [
        {'station': station['station'], **evidence}
        for station in stations for evidence in station['evidence']
        if evidence['label'] == 'looped_back'
    ]
    result = {
        'review': request['review'],
        'scope': request['scope'],
        'locale': request['locale'],
        'edition': edition['edition'],
        'epoch': request['epoch'],
        'at': request['at'],
        'since': request['since'],
        'candidate': candidate,
        'baseline': baseline,
        'stations': stations,
        'station_evidence': stations,
        'boot_menus': {station['station']: station['boot_menu'] for station in stations},
        'loopback_evidence': loopback_evidence,
        'conclusion': decision,
        'decision': decision,
        'reason': reason,
        'conclusion_detail': detail,
        'final_conclusion': detail,
        'confirmed': True,
        'reused': False,
    }
    db.execute('INSERT INTO locale_review VALUES(?,?,?,?,?,?,?,?)',
               (request['review'], request['scope'], request['locale'], edition['edition'],
                request['epoch'], candidate, request['at'], encode(result)))
    return result


def read(db, data):
    review = _first(data, ('review', 'review_id', 'receipt', 'key'), 'review')
    row = db.execute('SELECT * FROM locale_review WHERE review=?', (review,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_review', 'Review does not exist')
    return {**json.loads(row['result']), 'reused': True, 'requested_review': review}


def for_epoch(db, scope, locale, epoch):
    """Return confirmed conclusions keyed by candidate layout for live decisions."""
    rows = db.execute('SELECT * FROM locale_review WHERE scope=? AND locale=? AND epoch=?',
                      (scope, locale, epoch))
    return {row['candidate']: json.loads(row['result']) for row in rows}
