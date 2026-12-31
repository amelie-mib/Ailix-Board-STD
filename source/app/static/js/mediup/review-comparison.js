/** 07.03: 선택과 원문 대조는 저장된 현재 초안과 목표 AI 판 사이에서만 이루어진다. */
import { t } from '../i18n.js';
import { api } from './api.js';
import * as screenEvents from './events.js';
import { caseId, casesCrumb, crumbs, errorNotice, fill, h, link, screenRoot, shortTime } from './dom.js';
import { caseCrumb, patientLine, routeGate } from './labels.js';
import { citeChips, createSourcePane } from './review.js';

const changeKeys = {
    add: 'mediup.compare.add', remove: 'mediup.compare.remove', unit: 'mediup.compare.unit',
    date: 'mediup.compare.date', edit: 'mediup.compare.edit', source: 'mediup.compare.source',
};

export async function renderComparison() {
    const id = caseId();
    const root = screenRoot();
    root.classList.add('mu-panel__body--wide');
    const back = link(`/mediup/cases/${id}/review/edit`);
    const keep = () => h('a.mu-btn', { href: back, on: { click: () => screenEvents.action('COMPARE_KEEP') } }, t('mediup.compare.keep'));
    const retry = () => h('button.mu-btn', { type: 'button', on: { click: renderComparison } }, t('mediup.list.retry'));
    let draft, comparison, documents;
    fill(root, h('p.mu-note', { role: 'status' }, t('mediup.compare.loading')));
    try {
        const [caseView, patient, current, docs] = await Promise.all([api.getCase(id), api.patient(id), api.currentReview(id), api.documents(id)]);
        patientLine(patient);
        crumbs(casesCrumb(), caseCrumb(caseView.data), { label: t('mediup.compare.title') });
        draft = current;
        documents = new Map(docs.map((doc) => [doc.documentId, doc]));
        if (!draft.newerRevision) {
            fill(root, h('h1.mu-title', {}, t('mediup.compare.title')), h('p.mu-note', {}, t('mediup.compare.no_new')), keep());
            return;
        }
        comparison = await api.compare(id, draft.id, draft.newerRevision);
    } catch (error) {
        if (!routeGate(error, id)) fill(root, errorNotice(error), retry(), keep());
        return;
    }
    const chosen = new Set();
    const checks = [];
    const apply = h('button.mu-btn.mu-btn--primary', { id: 'mu-comparison-apply', type: 'button', disabled: true });
    const notice = h('div', { role: 'status' });
    const side = h('div.mu-comparison__source');
    let opener;
    const pane = createSourcePane(id, documents, () => { fill(side); opener?.focus(); });
    function source(_item, citation) {
        opener = document.activeElement;
        fill(side, pane.element);
        pane.show(citation);
        pane.element.scrollIntoView({ block: 'nearest' });
    }
    function actions() {
        apply.textContent = t('mediup.compare.apply', { n: chosen.size });
        apply.disabled = !chosen.size;
    }
    function value(item, isNew) {
        if (!item) return h('span.mu-note', {}, '–');
        return h('div', {}, h('p.mu-item__text', {}, item.text),
            isNew && !item.citations?.length ? h('p.mu-note', {}, t('mediup.compare.no_source')) : null,
            item.citations?.length ? h('div.mu-item__cites', {}, h('span.mu-note', {}, t('mediup.review.compare')), citeChips(item, documents, source)) : null);
    }
    const names = new Map(draft.sections.map((s) => [s.sectionId, s.title?.[document.documentElement.lang] || s.title?.ko || s.sectionId]));
    const rows = comparison.rows.map((row) => {
        const check = h('input', { type: 'checkbox', 'aria-label': [names.get(row.sectionId), t(changeKeys[row.change]), row.new?.text || row.current?.text].filter(Boolean).join(' · '),
            on: { change: (e) => { if (e.target.checked) chosen.add(row.id); else chosen.delete(row.id); actions(); } } });
        checks.push(check);
        return h('tr', {}, h('td', {}, check), h('td', {}, names.get(row.sectionId) || row.sectionId, h('p.mu-note', {}, t(changeKeys[row.change]))),
            h('td', {}, value(row.current, false)), h('td', {}, value(row.new, true)));
    });
    apply.addEventListener('click', async () => {
        if (apply.disabled || !chosen.size) return;
        apply.disabled = true;
        screenEvents.action('COMPARE_APPLY');
        checks.forEach((check) => { check.disabled = true; });
        try {
            await api.applyComparison(id, draft.id, draft.newerRevision, comparison.draftVersion, Array.from(chosen));
            screenEvents.result('COMPARE_APPLY', true);
            location.assign(back);
        } catch (error) {
            screenEvents.result('COMPARE_APPLY', false);
            if (routeGate(error, id)) return;
            fill(notice, errorNotice(error), retry());
            if (error.status !== 409 && error.status !== 412) {
                checks.forEach((check) => { check.disabled = false; });
                actions();
            }
        }
    });
    actions();
    const scope = (p) => t('mediup.compare.scope', { n: p.revisionNo, at: shortTime(p.composedAt), included: p.included,
        excluded: (p.excluded || []).reduce((total, group) => total + group.count, 0) });
    fill(root, h('h1.mu-title', {}, t('mediup.compare.title')), h('p.mu-lead', {}, t('mediup.compare.lead')),
        h('div.mu-comparison__versions', {},
            h('section.mu-card', {}, h('h2.mu-pane__title', {}, t('mediup.compare.draft', { n: draft.draftNo })), h('p', {}, scope(comparison.source))),
            h('section.mu-card', {}, h('h2.mu-pane__title', {}, t('mediup.compare.new')), h('p', {}, scope(comparison.target)))),
        h('div.mu-comparison', {}, h('div.mu-comparison__list', {},
            rows.length ? h('table.mu-table', {}, h('thead', {}, h('tr', {}, ['mediup.compare.choose', 'mediup.compare.change', 'mediup.compare.current', 'mediup.compare.new'].map((key) => h('th', { scope: 'col' }, t(key))))), h('tbody', {}, rows))
                : h('p.mu-empty', {}, t('mediup.compare.same'))), side),
        notice, h('div.mu-actions', {}, apply, keep()));
}
