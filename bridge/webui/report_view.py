"""Authorized, allowlisted report data for the Node renderer; never raw summaries."""
import json
from bridge.components import run
from bridge.webui import plan_view, secret_share


def _summary_view(plan, release):
    from bridge.webui import app as webapp
    runnable = plan.get('runnable', [])
    skipped = [s['component'] for s in plan['steps'] if s['component'] in runnable and s['action'] == 'SKIP']
    steps = []
    for step in plan['steps']:
        action, variant, reasons = webapp.shown_step(step, release)
        steps.append(dict(component=step['component'], action=action, variant=variant, reasons=reasons))
    return dict(plan_id=plan['plan_id'], target_id=plan['target']['target_id'],
                operation=plan['operation'], package_manager=plan['package_manager'],
                all_or_nothing=bool(plan.get('all_or_nothing')), host_key=plan['target']['host_key_sha256'],
                created_at=plan['created_at'], changes=[c for c in runnable if c not in skipped],
                skipped=skipped, held=[s['component'] for s in plan['steps'] if s['component'] not in runnable], steps=steps)


def _share(app, user, plan_id, plan):
    from bridge.webui import app as webapp
    record = app.shares.for_owner(plan_id, user)
    if not isinstance(record, dict):
        return None
    state = secret_share.ShareStore.status(record)
    result = dict(state=state, expires=webapp.share_when(record.get('expires_at')),
                  reveal_limit=secret_share.REVEAL_LIMIT,
                  reason=secret_share.FAILURES.get(record.get('reason')) or 'No password link was created.',
                  connections=[dict(id=c['id'], label=c['label']) for c in app.share_connections(user, plan)])
    if state == 'ready' and isinstance(record.get('link'), str) and secret_share.LINK_RE.fullmatch(record['link']):
        result['link'] = record['link']
    return result


def _report(app, user, plan_id, plan, host):
    from bridge.webui import app as webapp
    saved = run.runs_dir() / plan_id / 'summary.json'
    result = dict(state='missing', rows=[], panels=[], setup=[])
    if saved.is_symlink() or not saved.is_file():
        return result
    result['state'] = 'unreadable'
    try:
        with saved.open('rb') as handle:
            raw = handle.read(webapp.SAVED_SUMMARY_LIMIT + 1)
        if len(raw) > webapp.SAVED_SUMMARY_LIMIT:
            return result
        data = json.loads(raw.decode('utf-8'))
    except (OSError, ValueError, RecursionError):
        return result
    if not isinstance(data, dict) or not isinstance(data.get('results', []), list):
        return result
    status = data.get('status')
    result.update(state='ready', status=status if isinstance(status, str) and status in webapp.SAVED_STATUSES else 'unrecognised')
    finished = data.get('finished_at')
    result['finished_at'] = finished if isinstance(finished, str) and webapp.SAVED_AT_RE.fullmatch(finished) else None
    known = {s.get('component') for s in plan.get('steps', []) if isinstance(s, dict)}
    share = None
    for entry in data.get('results', []):
        if not isinstance(entry, dict) or not isinstance(entry.get('component'), str) or entry['component'] not in known:
            continue
        component, outcome = entry['component'], entry.get('outcome')
        result['rows'].append(dict(component=component, outcome=outcome if isinstance(outcome, str) and outcome in webapp.SAVED_OUTCOMES else 'unrecognised'))
        spec, access = webapp.PANEL_ACCESS.get(component), entry.get('access')
        if spec is not None and outcome == 'installed' and not isinstance(access, dict):
            # Installed, but its login was never published: the install's
            # owner may set it up now (connections only computed for them).
            owner = app.install_owner(plan_id) == user
            result['setup'].append(dict(component=component, title=spec['title'], owner=owner,
                                        connections=[dict(id=c['id'], label=c['label'])
                                                     for c in app.share_connections(user, plan)] if owner else []))
            continue
        if spec is None or outcome != 'installed' or not isinstance(access, dict):
            continue
        port = access.get('port')
        if (access.get('scheme') != 'https' or access.get('path') != spec['path'] or access.get('username') != spec['username']
                or type(port) is not int or not 1 <= port <= 65535 or (spec['port'] is not None and spec['port'] != port)):
            continue
        if share is None:
            share = _share(app, user, plan_id, plan)
        result['panels'].append(dict(title=spec['title'], url=f"https://{host or 'SERVER-ADDRESS'}:{port}{spec['path']}",
                                     username=spec['username'], checked=spec['checked'], missing_host=not bool(host),
                                     password_file=webapp.PANEL_PASSWORD_FILE[component], share=share))
    return result


def get_view(app, user, plan_id):
    """Authorize before reading a report or owner-only share. No passwords or revocation tokens."""
    state, plan = plan_view.plan_state(app, user, plan_id)
    if not state['historical'] and not state.get('already_run'):
        return state
    historical = state['historical']
    if historical:
        state = dict(state, **_summary_view(plan, not app.config.testing))
    host = app.connection_host(plan_id)
    if host is None and not historical and plan['target']['target_id'] not in app.temporary:
        try:
            host = app.host_of(plan['target']['target_id'])
        except run.RunError:
            pass
    report = _report(app, user, plan_id, plan, host)
    state = dict(state, report=report)
    if historical:
        state['legacy'] = (app.plan_owners.get(plan_id) or {}).get('connection') is None
        state['removed_server'] = plan_id not in app.plan_owners and app.removed_server(plan['target']['target_id'])
    else:
        state['already_run'] = (dict(status=report['status'], outcomes=', '.join(
            f"{r['component']}: {r['outcome']}" for r in report['rows']))
            if report['state'] == 'ready' else dict(status='unrecognised', outcomes=''))
    return state
