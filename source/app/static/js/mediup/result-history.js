/** 07.04. 버전의 저장 시점 자료로만 읽기 화면을 구성한다. */
import { lang, t } from '../i18n.js';
import { api } from './api.js';
import { caseId, casesCrumb, crumbs, errorNotice, fill, h, link, notFoundScreen, screenRoot, shortTime } from './dom.js';
import { caseCrumb, patientLine, routeGate } from './labels.js';

const labels = {
    ai: 'mediup.versions.ai', open: 'mediup.versions.open', save: 'mediup.versions.save',
    abandon: 'mediup.versions.abandon', approve: 'mediup.versions.approve',
    retract: 'mediup.versions.retract', copy_text: 'mediup.versions.copy_text', copied: 'mediup.versions.copy',
    manual_copy: 'mediup.versions.manual_copy', failed_copy: 'mediup.versions.failed_copy',
};

function title(row) {
    return t(labels[row.kind], { n: row.revisionNo ?? row.draftNo ?? row.seq, v: row.version });
}

function versionKey(row) {
    if (row.kind === 'ai') return `ai-${row.revisionNo}`;
    if (row.kind === 'approve') return `approval-${row.seq}`;
    return `draft-${row.draftNo}-${row.version}`;
}

export async function renderResultHistory() {
    const id = caseId();
    const root = screenRoot();
    const base = `/mediup/cases/${id}`;
    let records, view, patient;
    try {
        [records, { data: view }, patient] = await Promise.all([api.resultHistory(id), api.getCase(id), api.patient(id)]);
    } catch (error) {
        if (!routeGate(error, id)) fill(root, errorNotice(error), h('p', {}, t('mediup.versions.failed')), retry());
        return;
    }
    patientLine(patient);
    crumbs(casesCrumb(), caseCrumb(view), { label: t('mediup.versions.title') });
    const list = h('div.mu-doclist');
    const detail = h('section', { id: 'mu-historical-version', tabindex: '-1', 'aria-live': 'polite' });
    const latest = h('a.mu-btn', { href: link(`${base}/summary`) }, t('mediup.versions.latest'));
    let compare = null;
    const { approval } = await api.features().catch(() => ({}));
    if (approval) {
        const state = await api.reviewState(id).catch(() => null);
        const current = state?.items?.find((item) => item.status === 'current');
        if (state?.openReview) {
            latest.href = link(`${base}/review/edit`);
            const currentDraft = await api.currentReview(id).catch(() => null);
            if (currentDraft?.newerRevision) compare = h('a.mu-btn', { href: link(`${base}/review/compare`) }, t('mediup.compare.title'));
        }
        else if (current) latest.href = link(`${base}/approvals/${current.seq}`);
    }
    const selectors = new Map();
    function selectRow(selected) {
        for (const [row, button] of selectors) {
            const active = row === selected;
            button.setAttribute('aria-pressed', String(active));
            if (active) button.parentElement.setAttribute('aria-current', 'true');
            else button.parentElement.removeAttribute('aria-current');
        }
    }
    let generation = 0;
    function retry() {
        return h('button.mu-btn', { type: 'button', on: { click: () => location.reload() } }, t('mediup.list.retry'));
    }
    async function openVersion() {
        const mine = ++generation;
        fill(detail);
        const key = new URLSearchParams(location.search).get('version');
        if (!key) { selectRow(null); return; }
        const row = records.find((item) => item.available && versionKey(item) === key);
        if (!row) { notFoundScreen(); return; }
        selectRow(row);
        try {
            const version = row.kind === 'ai' ? await api.historicalRevision(id, row.revisionNo)
                : row.kind === 'approve' ? await api.approval(id, row.seq)
                : await api.historicalDraft(id, row.draftNo, row.version);
            if (mine !== generation) return;
            fill(detail, h('h2.mu-title', {}, title(row)), h('p.mu-note', {}, shortTime(row.at)),
                (version.sections || []).map((section) => h('section', {},
                    h('h3', {}, section.title?.[lang] || section.title?.ko || section.sectionId),
                    section.items?.length ? h('ul', {}, section.items.map((item) => h('li', {}, item.text)))
                        : h('p.mu-note', {}, t('mediup.section.not_found')))));
            detail.focus();
        } catch (error) {
            if (mine === generation && !routeGate(error, id)) fill(detail, errorNotice(error), retry());
        }
    }
    for (const row of records) {
        const meta = [shortTime(row.at), row.by || (row.kind === 'ai' && row.trigger === 'initial' ? t('mediup.versions.system') : ''), row.composer, row.form,
            row.documents != null ? t('mediup.versions.documents', { n: row.documents }) : null,
            t(row.available ? 'mediup.versions.kept' : 'mediup.versions.event_only')].filter(Boolean).join(' · ');
        const url = new URL(location.href);
        url.searchParams.set('version', versionKey(row));
        const select = h('button.mu-btn.mu-btn--link.mu-doclist__main', {
            type: 'button', 'aria-pressed': 'false', on: { click: () => selectRow(row) },
        }, h('span.mu-doclist__name', {}, title(row)), h('span.mu-doclist__meta', {}, meta));
        selectors.set(row, select);
        list.append(h('div.mu-doclist__row', {}, select, row.available ? h('a.mu-btn.mu-btn--sm', { href: url.pathname + url.search,
                on: { click: (event) => {
                    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                    event.preventDefault();
                    history.pushState(null, '', url);
                    openVersion();
                } } }, t('mediup.versions.view')) : null));
    }
    fill(root, h('h1.mu-title', {}, t('mediup.versions.title')), h('p.mu-lead', {}, t('mediup.versions.lead')),
        latest, compare, records.length ? list : h('p.mu-empty', {}, t('mediup.versions.empty')), detail);
    window.addEventListener('popstate', openVersion);
    await openVersion();
}
