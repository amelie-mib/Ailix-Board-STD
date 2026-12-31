/** A report refers to a saved revision and citation. Clinical text is never submitted. */
import { t } from '../i18n.js';
import { api } from './api.js';
import { h, fill, errorNotice } from './dom.js';
import { minuteTime, routeGate } from './labels.js';
import * as screenEvents from './events.js';

export function reportControl(id, revisionNo, item, citation, reason) {
    const body = { revisionNo, itemId: item.itemId, citationIndex: item.citations.indexOf(citation), reasonCode: reason };
    return createReportControl(id, () => api.reportSource(id, body), false);
}

export function extractionReportControl(id, documentId) {
    return createReportControl(id, () => api.reportExtraction(id, documentId), true);
}

function createReportControl(id, send, extraction) {
    const element = h('div.mu-actions.mu-actions--tight');
    const submit = h('button.mu-btn.mu-btn--sm', { type: 'button', id: 'mu-report-link' }, t(extraction ? 'mediup.source.action_extraction' : 'mediup.source.report'));
    const result = h('div', { role: 'status' });
    let receipt;
    async function load() {
        if (submit.disabled) return;
        submit.disabled = true;
        try {
            const data = receipt
                ? await api.sourceReport(id, receipt)
                : await send();
            if (!element.isConnected) return;
            if (receipt) {
                screenEvents.enter('05.06a');
                fill(result, h('p', {}, t('mediup.source.received', { no: data.reportNo })),
                    h('p.mu-note', {}, t('mediup.source.pending')),
                    h('p.mu-note', {}, data.revisionNo == null ? t('mediup.source.document_detail', { at: minuteTime(data.at) }) : t('mediup.source.detail', { at: minuteTime(data.at), n: data.revisionNo })));
            } else {
                receipt = data.reportNo;
                screenEvents.result('REPORT_CREATE', true, { ref: receipt });
                fill(result, h('p', {}, t(extraction ? 'mediup.source.sent_extraction' : 'mediup.source.sent_citation')), h('p.mu-note', {}, t('mediup.source.received', { no: receipt })));
            }
            submit.textContent = t('mediup.source.result');
        } catch (failure) {
            if (!element.isConnected || routeGate(failure, id)) return;
            if (!receipt) screenEvents.result('REPORT_CREATE', false, { reasonCode: failure.code });
            fill(result, !receipt ? h('p', {}, t('mediup.source.submit_failed')) : null, errorNotice(failure));
            submit.textContent = t('mediup.list.retry');
        } finally {
            submit.disabled = false;
        }
    }
    submit.addEventListener('click', load);
    fill(element, submit, result);
    return element;
}
