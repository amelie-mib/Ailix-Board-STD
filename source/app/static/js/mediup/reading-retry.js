/** 07.01 의료진이 다시 요청한 문서 읽기 한 건의 서버 상태. */
import { t } from '../i18n.js';
import { api } from './api.js';
import { caseId, casesCrumb, crumbs, elapsed, errorNotice, fill, h, link, refLine, screenRoot, shortTime } from './dom.js';
import { caseCrumb, patientLine, routeGate } from './labels.js';

export async function renderReadingRetry() {
    const id = caseId();
    const doc = decodeURIComponent(location.pathname.split('/').at(-2));
    const base = `/mediup/cases/${id}`;
    const root = screenRoot();
    let timer;
    let active = true;
    window.addEventListener('pagehide', () => { active = false; clearTimeout(timer); }, { once: true });
    try {
        const [view, patient] = await Promise.all([api.getCase(id), api.patient(id)]);
        patientLine(patient);
        crumbs(casesCrumb(), caseCrumb(view.data), { label: t('mediup.retry.title') });
    } catch (error) {
        if (!routeGate(error, id)) fill(root, errorNotice(error));
        return;
    }
    const state = h('div', { id: 'mu-retry-state', 'aria-live': 'polite' });
    const actions = h('div.mu-actions');
    const refresh = h('button.mu-btn', { type: 'button' }, t('mediup.retry.updated'));
    const statusText = { queued: 'mediup.retry.queued', running: 'mediup.retry.running', done: 'mediup.retry.done', failed: 'mediup.retry.failed' };
    fill(root, h('h1.mu-title', {}, t('mediup.retry.title')), state, actions,
        h('div.mu-actions', {}, refresh,
            h('a.mu-btn', { href: link(`${base}/progress`) }, t('mediup.retry.progress')),
            h('a.mu-btn', { href: link(`${base}/failures`) }, t('mediup.fail.title'))));
    async function load() {
        clearTimeout(timer);
        refresh.disabled = true;
        try {
            const value = await api.retryStatus(id, doc);
            if (!active) return;
            const pending = ['queued', 'running'].includes(value.reading);
            fill(state,
                h('p.mu-card__label', {}, t('mediup.retry.request', { n: value.position, at: shortTime(value.requestedAt) })),
                value.requestedBy ? h('p.mu-note', {}, t('mediup.retry.actor', { actor: value.requestedBy })) : null,
                h('h2.mu-subtitle', {}, t(statusText[value.reading])),
                pending ? h('p', {}, t('mediup.retry.time', { elapsed: elapsed(value.requestedAt) })) : null,
                value.errorRef ? refLine(value.errorRef) : null,
                h('p.mu-note', {}, t('mediup.retry.kept')));
            fill(actions,
                value.baseRevisionNo ? h('a.mu-btn', { href: link(`${base}/result-history?version=ai-${value.baseRevisionNo}`) },
                    t('mediup.retry.current', { n: value.baseRevisionNo, at: shortTime(value.baseCreatedAt) })) : null,
                value.newRevisionNo ? h('a.mu-btn', { href: link(`${base}/result-history?version=ai-${value.newRevisionNo}`) },
                    t('mediup.retry.result', { n: value.newRevisionNo })) : null);
            const draft = value.newRevisionNo ? await api.currentReview(id).catch(() => null) : null;
            if (!active) return;
            actions.append(draft?.newerRevision === value.newRevisionNo && value.newRevisionNo
                ? h('a.mu-btn', { href: link(`${base}/review/compare`) }, t('mediup.compare.title'))
                : h('button.mu-btn', { type: 'button', disabled: true }, t('mediup.compare.title')));
            if (pending) timer = setTimeout(load, 3000);
        } catch (error) {
            if (active && !routeGate(error, id)) { fill(state, errorNotice(error)); fill(actions); }
        } finally {
            refresh.disabled = false;
        }
    }
    refresh.addEventListener('click', load);
    await load();
}
