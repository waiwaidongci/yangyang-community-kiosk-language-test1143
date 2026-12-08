"""Decision inputs, operator previews, and the service-specific policy."""
import unicodedata
from .editions import identifier, identifiers, integer, switch


def text(value, label, limit=120):
    if not isinstance(value, str):
        raise ValueError(f'{label} must be text')
    clean = ' '.join(unicodedata.normalize('NFKC', value).strip().casefold().split())
    if not 1 <= len(clean) <= limit:
        raise ValueError(f'{label} must contain 1–{limit} characters')
    return clean


def integer_field(record, key, maximum, minimum=0):
    return integer(record[key], key, minimum, maximum)


def window(data):
    start = integer_field(data, 'from', 86400)
    end = integer_field(data, 'until', 86400)
    if start >= end:
        raise ValueError('until must follow from')
    return start, end


def settings(data):
    return {'holdout_bp': integer(data.get('holdout_bp', 0), 'holdout_bp', 0, 10000),
            'min_sample': integer(data.get('min_sample', 3), 'min_sample', 1, 500),
            'budget': integer(data.get('budget', 180), 'budget', 1, 3600),
            'scope_floor': integer(data.get('scope_floor', 2), 'scope_floor', 1, 30)}


def segment(request):
    return request['segment']


def choice(key, score, reason, **details):
    return {'key': key, 'score': round(score, 5), 'reason': reason, **details}


def score_order(options):
    return sorted(options, key=lambda row: (-row['score'], row['key']))


def key_and_label(data):
    return {'key': identifier(data['key'], 'key'), 'label': text(data['label'], 'label')}


def preview(data):
    """Compare inputs without recording real exposures or traffic leases."""
    context_values = context(data['context'])
    options = data['entries']
    if not isinstance(options, list) or not 1 <= len(options) <= 40:
        raise ValueError('entries must contain 1–40 candidate objects')
    candidates, observation_states = {}, {}
    for item in options:
        if not isinstance(item, dict):
            raise ValueError('Each entry must be an object')
        normalized = option(item)
        key = normalized['key']
        if key in candidates:
            raise ValueError('Candidate key is duplicated')
        candidates[key] = normalized
        proposed = item.get('frame')
        if proposed is None:
            observation_states[key] = {'state': 'missing', 'values': {}}
            continue
        if not isinstance(proposed, dict) or not isinstance(proposed.get('payload'), dict):
            raise ValueError('A frame needs a schema version and payload')
        schema = integer(proposed['schema'], 'schema', 1, 99)
        try:
            values = observation(schema, proposed['payload'])
        except (KeyError, TypeError, ValueError):
            observation_states[key] = {'state': 'invalid', 'values': {}}
        else:
            observation_states[key] = {'state': 'fresh', 'values': values, 'schema': schema}
    baseline = identifier(data['baseline'], 'baseline')
    if baseline not in candidates:
        raise ValueError('baseline must identify a candidate')
    config = {'settings': settings(data), 'baseline': baseline, 'entries': candidates}
    order = select(config, context_values, observation_states, {}, integer(data.get('bucket', 0), 'bucket', 0, 9999),
                  {})
    return {'results': order, 'missing': sorted(set(candidates) - {item['key'] for item in order}),
            'states': {key: frame['state'] for key, frame in observation_states.items()}}


LABELS = ('navigation_completed', 'looped_back', 'screen_unreadable')
WINDOW = 300
SHADOW = False
ACTIONS = dict(stage='stage-kiosk-language-layouts', publish='launch-language-layout', bind='bind-kiosk-renderer',
               observe='ingest-locale-smoke-result', decide='assign-language-menu', feedback='record-kiosk-outcome')


def option(data):
    return {**key_and_label(data), 'locales': identifiers(data['locales'], 'locales'),
            'columns': integer_field(data, 'columns', 6, 1), 'min_version': integer_field(data, 'min_version', 99, 1),
            'right_to_left': switch(data['right_to_left'], 'right_to_left'), 'accessible': switch(data['accessible'], 'accessible')}


def observation(schema, data):
    if schema == 1:
        return {'loaded': switch(data['glyphs_ready'], 'glyphs_ready'), 'latency': None, 'supports_rtl': False}
    if schema != 2:
        raise ValueError('Unsupported kiosk feed version')
    return {'loaded': switch(data['text_ready'], 'text_ready'), 'latency': integer_field(data, 'ready_ms', 20000),
            'supports_rtl': switch(data['rtl_verified'], 'rtl_verified')}


def context(data):
    return {'segment': identifier(data['locale'], 'locale'), 'subject': identifier(data['station'], 'station'),
            'group': identifier(data['exclusive_family'], 'exclusive_family'), 'version': integer_field(data, 'version', 99, 1),
            'choices': integer_field(data,'languages_visible', 15, 1), 'rtl': switch(data['rtl'], 'rtl'),
            'accessible': switch(data.get('accessible', False), 'accessible')}


def assignment_key(request):
    return request['input']['group'] + ':' + request['input']['subject']


def lease(request, assignment, current):
    if assignment['selected'] in (None, current['baseline']):
        return None
    return request['input']['subject'], request['input']['group'], WINDOW


def supports(item, ask):
    return (ask['segment'] in item['locales'] and ask['version'] >= item['min_version'] and
            ask['choices'] <= item['columns'] * 3 and (not ask['rtl'] or item['right_to_left']) and
            (not ask['accessible'] or item['accessible']))


def guard(counts, policy):
    events_for_locale = sum(counts.get(label, 0) for label in LABELS)
    if events_for_locale and counts.get('screen_unreadable', 0):
        return 'unreadable_screen'
    if events_for_locale >= policy['min_sample'] and counts.get('looped_back', 0) * 3 >= events_for_locale:
        return 'navigation_loop'
    return None


def select(active, ask, sources, history, bucket, confirmed=None):
    cfg, control, fallback = active['settings'], active['baseline'], 'holdout_control'
    if bucket >= cfg['holdout_bp']:
        qualifying = [key for key, item in active['entries'].items() if key != control and supports(item, ask)]
        if qualifying:
            candidate = qualifying[(bucket - cfg['holdout_bp']) % len(qualifying)]
            frame = sources[candidate]
            observation = frame['values']
            item_history = history.get(candidate, {})
            locale_counts = item_history.get('segments', {}).get(ask['segment'], {})
            verdict = (confirmed or {}).get(candidate)
            if verdict:
                # A confirmed conclusion is immutable for this publication
                # epoch: later ordinary feedback cannot change it, so the raw
                # loopback counts are no longer consulted.  Unreadable reports
                # still stop delivery at once, for the whole language.
                if locale_counts.get('screen_unreadable'):
                    failure = 'unreadable_screen'
                else:
                    failure = confirmed_failure(verdict, ask)
            else:
                failure = guard(locale_counts, cfg)
            if failure:
                fallback = failure
            elif (frame['state'] == 'fresh' and observation['loaded'] and observation['latency'] is not None and
                    observation['latency'] <= cfg['budget'] and (not ask['rtl'] or observation['supports_rtl'])):
                return [choice(candidate, 1.0, 'treatment_layout', locale=ask['segment'], ready_ms=observation['latency'])]
            else:
                fallback = 'renderer_unverified'
    layout = active['entries'][control]
    return ([choice(control, 0.0, fallback, locale=ask['segment'])]
            if supports(layout, ask) and sources[control]['state'] != 'disabled' else [])


def confirmed_failure(verdict, ask):
    """Apply a confirmed per-language conclusion until the epoch changes.

    A loopback verdict only keeps the language on its normal layout where the
    review found the problem; a review that stopped a single station only
    returns that terminal to the normal layout.  A confirmed "continue" keeps
    the candidate despite later ordinary feedback, because the conclusion is
    immutable for this publication epoch.  An unreadable report is handled
    before this function and is never overridable.
    """
    decision = verdict.get('conclusion') or verdict.get('decision')
    if decision == 'continue':
        return None
    if decision not in ('stop_locale', 'stop_station'):
        return None
    detail = verdict.get('conclusion_detail') or verdict.get('final_conclusion') or {}
    stopped = detail.get('stop_stations') or []
    if not stopped:
        if decision == 'stop_station':
            stopped = [ask['subject']]
        else:
            stopped = detail.get('exposed_stations') or [ask['subject']]
    if ask['subject'] in stopped:
        return 'navigation_loop'
    return None
