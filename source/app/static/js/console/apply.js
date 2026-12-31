/**
 * ADM 03.05 적용 전 확인 · 03.05a 검증 완료와 설정 적용 · 03.05b 설정 적용 완료
 *
 * 설정 초안 저장과 활성 설정 적용은 별개다. [검증 실행]이 통과한 뒤에만 03.05a 로 가고,
 * 검증 뒤 설정 초안이 바뀌면 다시 검증한다. 다른 관리자가 먼저 적용했으면(409) 03.06 으로 보낸다.
 * 03.05b 는 모든 대상의 반영을 확인한 뒤에만 '적용 완료'로 그린다.
 */

import { t } from '../i18n.js';
import { approvalActions, approvalBanner, returnedBanner } from './approval.js';
import { executeDialog, noApprover } from './execute.js';
import { api, page, requestId } from './http.js';
import { banner, button, dialog, failed, flash, forbidden, h, loading, ready, showFlash, textLink, toast } from './ui.js';
import { AREA_LABELS, AREA_SCREENS, TIMING_LABELS, betweenText, changeText, classLabel, impactText, itemLabel, problemText, stepper, tiles } from './policy-ui.js';

const CONFLICT = 'POLICY_VERSION_CONFLICT';

/** 버전 끝 숫자의 읽는 소리로 목적격 조사를 고른다: P-13 은 done_banner(을), P-12 는 done_banner_alt(를) */
function doneBannerKey(label) {
    const last = String(label || '').slice(-1);
    return last !== '' && '2459'.includes(last) ? 'console.apply.done_banner_alt' : 'console.apply.done_banner';
}

/** 2026-11-11 15:00 (브라우저 시간대) */
function stamp(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function dl(rows, size = 'cs-dl--wide') {
    return h('dl', { class: `cs-dl cs-dl--table ${size}` }, rows.filter(Boolean).map(([label, value, key]) => h('div', { dataset: key ? { row: key } : undefined },
        h('dt', {}, label), h('dd', {}, value))));
}

function section(id, title, ...children) {
    return h('section', { 'aria-labelledby': id }, h('h2', { class: 'cs-section-title', id }, title), ...children);
}

/** 409 의 기준 버전을 03.06 에 넘긴다. 내 설정 초안이 어느 버전에서 시작했는지 보이려고 */
function toConflict(error) {
    const base = error?.details?.baseVersion;
    location.assign(page('/console/conflict', Number.isInteger(base) ? { base } : {}));
}

/** 다른 관리자가 저장한 설정 초안이 섞였을 때(Q-75 보완 ①) */
function othersBanner(data) {
    return data.othersIncluded
        ? banner('warning', t('console.apply.others_title'), t('console.apply.others'), { id: 'console-apply-others' })
        : null;
}

/** 보존 기간이 줄어드는 변경(Q-75 보완 ⑥) */
function shortened(validation) {
    return (validation?.impacts || []).find((i) => i.kind === 'RETENTION' && i.shortened && i.shortened.length) || null;
}

/** 바뀐 항목 표: 영역 · 항목 · 변경 · 적용 시점 · 저장한 사람 */
function changesTable(changes, savers = {}) {
    return h('div', { class: 'cs-table-wrap cs-apply-changes' }, h('table', { class: 'cs-table', id: 'console-apply-changes', 'aria-label': t('console.apply.tile_draft') },
        h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, t('console.apply.col_area')),
            h('th', { scope: 'col' }, t('console.apply.col_item')),
            h('th', { scope: 'col' }, t('console.apply.col_change')),
            h('th', { scope: 'col' }, t('console.apply.col_timing')),
            h('th', { scope: 'col' }, t('console.apply.col_saver')))),
        h('tbody', {}, changes.map((c) => h('tr', { dataset: { area: c.area, item: c.key } },
            h('td', { class: 'cs-nowrap' }, t(AREA_LABELS[c.area])),
            h('th', { scope: 'row' }, itemLabel(c)),
            h('td', {}, betweenText(c)),
            h('td', { class: 'cs-nowrap' }, t(TIMING_LABELS[c.timing])),
            h('td', { class: 'cs-nowrap', dataset: { saver: savers[c.area]?.mine ? 'mine' : 'other' } }, savers[c.area]?.name || '–'))))));
}

function impactList(validation, skip = null) {
    const impacts = (validation?.impacts || []).filter((i) => i.kind !== skip);
    if (!impacts.length) return null;
    return h('ul', { class: 'cs-list', id: 'console-apply-impacts' }, impacts.map((i) => h('li', { dataset: { kind: i.kind } }, impactText(i))));
}

// ---------------------------------------------------------------- 03.05

export function startApply() {
    const root = document.getElementById('console-screen');
    let data = null;
    let notice = null;

    async function load() {
        loading(root);
        try {
            data = await api('GET', '/settings/apply');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.apply.err_load'), load);
            return;
        }
        render();
        showFlash();
    }

    async function validate(trigger) {
        trigger.disabled = true;
        notice = null;
        try {
            data = await api('POST', '/settings/apply/validate', { draftId: data.draftId, expectedVersion: data.expectedVersion, requestId: requestId() });
        } catch (error) {
            if (error.code === CONFLICT) { toConflict(error); return; }
            if (error.code === 'VALIDATION_STALE' || error.code === 'DRAFT_CHANGED') notice = t('console.apply.stale');
            else if (error.code === 'NO_DRAFT') notice = t('console.apply.empty');
            else notice = t('console.apply.err_validate');
            try { data = await api('GET', '/settings/apply'); } catch { /* 아래 render 가 이전 값을 그린다 */ }
        }
        render();
    }

    function statusNote() {
        return {
            DRAFT: t('console.apply.not_validated'),
            VALIDATED: t('console.apply.validated'),
            FAILED: t('console.apply.validation_failed'),
            STALE: t('console.apply.revalidate'),
        }[data.status] || '';
    }

    function result() {
        const v = data.validation;
        if (data.status === 'STALE') return banner('warning', t('console.apply.revalidate'), t('console.apply.stale'), { id: 'console-apply-result' });
        if (data.status === 'FAILED') {
            return h('div', { id: 'console-apply-result' },
                banner('error', t('console.apply.validation_failed'), t('console.apply.failed'), { role: 'alert' }),
                // 예외 '검증 실패 항목: 해당 영역 편집 화면 링크 제공'
                h('ul', { class: 'cs-list', id: 'console-apply-errors' }, v.errors.map((e) => h('li', { dataset: { code: e.code, area: e.area } },
                    `${t(AREA_LABELS[e.area])}: ${problemText(e, e.code)} `,
                    AREA_SCREENS[e.area] ? textLink(t('console.apply.edit'), page(AREA_SCREENS[e.area])) : null))));
        }
        if (data.status === 'VALIDATED') {
            return h('div', { id: 'console-apply-result' },
                banner('success', t('console.apply.validated'), t('console.apply.validated_body'), {}),
                impactList(v, 'RETENTION'));
        }
        return null;
    }

    function render() {
        // ⑪ [설정 초안 수정]: 검증에 실패했으면 첫 실패 항목의 영역, 아니면 첫 변경 영역으로 간다
        const failedArea = data.status === 'FAILED' ? (data.validation.errors.find((e) => AREA_SCREENS[e.area]) || {}).area : null;
        const editHref = page(AREA_SCREENS[failedArea || data.areas[0]] || '/console/settings');
        if (data.status === 'NO_DRAFT') {
            ready(root,
                stepper(1),
                banner('neutral', t('console.apply.banner_title'), t('console.apply.banner'), { id: 'console-apply-state' }),
                h('p', { class: 'cs-state', id: 'console-apply-empty' }, t('console.apply.empty')),
                notice ? h('p', { class: 'cs-help cs-help--warn', role: 'alert' }, notice) : null,
                h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' }, textLink(t('console.apply.current_link'), page('/console/settings')))));
            return;
        }
        const validated = data.status === 'VALIDATED';
        // ⑦-1 보존 기간 변경으로 만료되는 삭제 요청. 수는 검증 결과에 있다
        const retention = (data.validation?.impacts || []).find((i) => i.kind === 'RETENTION');
        ready(root,
            stepper(1),
            banner('info', t('console.apply.banner_title'), t('console.apply.banner'), { id: 'console-apply-state' }),
            othersBanner(data),
            tiles([
                { key: 'current', label: t('console.apply.tile_current'), value: data.policyVersion || '—', note: t('console.apply.before') },
                { key: 'draft', label: t('console.apply.tile_draft'), value: data.draftId, note: statusNote() },
                { key: 'target', label: t('console.apply.tile_target'), value: t('console.apply.target_value'), note: t('console.apply.target_note') },
            ]),
            section('console-apply-impact', t('console.apply.section_impact'),
                dl([
                    [t('console.apply.new_requests'), t('console.apply.new_requests_value'), 'new'],
                    [t('console.apply.in_progress'), t('console.apply.in_progress_value'), 'progress'],
                    [t('console.apply.existing'), t('console.apply.existing_value'), 'existing'],
                    [t('console.apply.restore'), t('console.apply.restore_value'), 'restore'],
                    retention && [t('console.apply.expiring'), t(retention.purgeConfirm ? 'console.apply.expiring_confirm' : 'console.apply.expiring_value', {
                        n: retention.count, date: retention.graceEnd.slice(0, 10), days: retention.graceDays,
                    }), 'expiring'],
                ]),
                changesTable(data.changes, data.savers)),
            result(),
            validated ? null : h('p', { class: 'cs-footnote', id: 'console-apply-why' }, t('console.apply.disabled_reason')),
            notice ? h('p', { class: 'cs-help cs-help--warn', role: 'alert', id: 'console-apply-error' }, notice) : null,
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
                h(validated ? 'a' : 'button', validated
                    ? { class: 'cs-btn cs-btn--primary cs-btn--md', href: page('/console/apply/confirm'), 'data-action': 'confirm' }
                    : { type: 'button', class: 'cs-btn cs-btn--secondary cs-btn--md', disabled: true, 'data-action': 'confirm' },
                t('console.apply.confirm')),
                h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', href: editHref, 'data-action': 'edit' }, t('console.apply.edit')),
                button(t('console.apply.validate'), validated ? 'secondary' : 'primary', 'md', { 'data-action': 'validate', onclick: (event) => validate(event.currentTarget) }))));
    }

    load();
}

// ---------------------------------------------------------------- 03.05a

export function startApplyConfirm() {
    const root = document.getElementById('console-screen');
    // 응답을 잃고 다시 보낼 때는 같은 값, 승인 요청이 남은 뒤에는 새 값
    let once = requestId();
    let data = null;
    let reasonError = null;
    let refError = null;
    let notice = null;
    let reasonText = '';
    let refText = '';

    async function load() {
        loading(root);
        try {
            data = await api('GET', '/settings/apply');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.apply.err_load'), load);
            return;
        }
        if (data.status !== 'VALIDATED') {
            // 검증하지 않았거나 검증 뒤 바뀌었으면 03.05 에서 다시 검증한다
            if (data.status === 'STALE') flash(t('console.apply.stale'));
            location.replace(page('/console/apply'));
            return;
        }
        render();
    }

    /** 보존 기간이 줄면 대상 수와 유예 종료일을 한 번 더 확인한다. 서버도 확인 없이는 422 로 막는다 */
    function confirmShorten(trigger, impact) {
        dialog({
            title: t('console.apply.shorten_title'),
            body: [
                h('p', {}, t('console.apply.shorten_body', { n: impact.count, date: impact.graceEnd.slice(0, 10), days: impact.graceDays })),
                h('p', { class: 'cs-help' }, impact.shortened.map(classLabel).join(', ')),
            ],
            actions: [
                { label: t('console.common.cancel'), variant: 'secondary', onclick: (done) => done() },
                { label: t('console.apply.shorten_go'), variant: 'primary', name: 'shorten-confirm', onclick: (done) => { done(); execute(trigger, true); } },
            ],
        });
    }

    async function submit(trigger) {
        reasonError = reasonText.trim() ? null : t('console.apply.err_reason');
        refError = data.approvalRefRequired && !refText.trim() ? t('console.apply.err_ref') : null;
        if (reasonError || refError) { render(); return; }
        const impact = shortened(data.validation);
        if (impact) { confirmShorten(trigger, impact); return; }
        execute(trigger, false);
    }

    /** 사유와 비밀번호를 확인한 뒤 적용한다. 2인 승인이면 승인 요청을 보낸다 */
    function execute(trigger, retentionConfirmed) {
        const asking = data.twoPerson.required;
        executeDialog({
            title: t('console.apply.apply'),
            body: [h('p', {}, t(asking ? 'console.apply.two_person' : 'console.apply.execute_body'))],
            confirm: t(asking ? 'console.apply.request_approval' : 'console.apply.apply'),
            reason: reasonText.trim(),
            send: (value) => send(value, retentionConfirmed),
            fail: (error) => failedApply(trigger, error),
        });
    }

    async function send({ reason, password }, retentionConfirmed) {
        reasonText = reason;
        const job = await api('POST', '/settings/apply', {
            draftId: data.draftId,
            validationId: data.validation.validationId,
            diffHash: data.validation.diffHash,
            expectedVersion: data.expectedVersion,
            reason,
            approvalRef: refText.trim() || null,
            retentionConfirmed,
            password,
            requestId: once,
        });
        if (!job.jobId) {
            // 202: 승인 요청만 남겼다
            data = job;
            once = requestId();
            notice = null;
            toast(t('console.apply.approval_sent'));
            render();
            return;
        }
        location.replace(page(`/console/apply/jobs/${job.jobId}`));
    }

    function failedApply(trigger, error) {
        if (error.code === CONFLICT) { toConflict(error); return; }
        if (error.code === 'RETENTION_CONFIRM_REQUIRED') {
            const impact = shortened(data.validation);
            if (impact) { confirmShorten(trigger, impact); return; }
        }
        if (error.code === 'VALIDATION_STALE' || error.code === 'DRAFT_CHANGED' || error.code === 'VALIDATION_REQUIRED') {
            flash(t('console.apply.stale'));
            location.replace(page('/console/apply'));
            return;
        }
        if (error.code === 'NO_APPROVER' || error.code === 'APPROVAL_PENDING' || error.code === 'APPROVAL_REQUIRED') { load(); return; }
        if (error.code === 'APPROVAL_REF_REQUIRED') refError = t('console.apply.err_ref');
        else if (error.status === 422 && !reasonText.trim()) reasonError = t('console.apply.err_reason');
        else if (error.code === 'TWO_PERSON_MANAGERS') notice = t('console.session.err_two_person_managers');
        else notice = t('console.apply.err_apply');
        render();
    }

    /** 2인 승인: 기다리는 승인 요청과, 승인할 사람이 없을 때의 안내 */
    function approvalState() {
        const two = data.twoPerson;
        if (two.pending) return approvalBanner(two.pending);
        return [
            returnedBanner(two.returned),
            two.approverMissing ? noApprover() : null,
            two.offMixed ? banner('info', t('console.apply.off_mixed_title'), t('console.apply.off_mixed'), { id: 'console-apply-off-mixed' }) : null,
        ];
    }

    /** 승인하면 바로 적용되므로 03.05b 로, 반려와 요청 취소는 이 화면에서 다시 읽는다 */
    function decided(result, action) {
        if (action === 'approve' && result.jobId) location.replace(page(`/console/apply/jobs/${result.jobId}`));
        else if (action === 'reject') location.replace(page('/console/overview'));
        else load();
    }

    function render() {
        const summary = data.changes.map(changeText).join(', ');
        const reasonId = 'console-apply-reason';
        const refId = 'console-apply-ref';
        // ⑥-2 승인을 기다리는 동안은 읽기 전용. 요청한 사유와 승인 번호를 보인다
        const asked = data.twoPerson.pending;
        const reasonValue = asked ? asked.reason : reasonText;
        const refValue = asked ? asked.approvalRef || '' : refText;
        ready(root,
            stepper(2),
            banner('success', t('console.apply.validated'), t('console.apply.confirm_banner', { changes: summary, version: data.policyVersion || '—', draft: data.draftId }), { id: 'console-apply-state' }),
            approvalState(),
            othersBanner(data),
            section('console-apply-effects', t('console.apply.section_effects'),
                dl([
                    [t('console.apply.new_requests'), t('console.apply.effect_new'), 'new'],
                    [t('console.apply.effect_files'), t('console.apply.effect_files_value'), 'files'],
                    [t('console.apply.effect_approved'), t('console.apply.effect_approved_value'), 'approved'],
                ]),
                impactList(data.validation)),
            h('div', { class: 'cs-form cs-form--grid' },
                h('div', { class: 'cs-field' },
                    h('label', { class: 'cs-field__label', for: reasonId }, t('console.apply.reason')),
                    h('input', {
                        class: 'cs-input cs-input--asked', id: reasonId, maxlength: 500, value: reasonValue, readonly: Boolean(asked), 'aria-invalid': reasonError ? 'true' : undefined,
                        'aria-describedby': reasonError ? `${reasonId}-error` : undefined,
                        oninput: (event) => { reasonText = event.target.value; },
                    }),
                    reasonError ? h('p', { class: 'cs-help cs-help--warn', id: `${reasonId}-error`, role: 'alert' }, reasonError) : null),
                h('div', { class: 'cs-field' },
                    h('label', { class: 'cs-field__label', for: refId }, t('console.apply.approval_ref')),
                    h('input', {
                        class: 'cs-input cs-input--asked', id: refId, maxlength: 64, value: refValue, readonly: Boolean(asked), 'aria-invalid': refError ? 'true' : undefined,
                        'aria-describedby': refError ? `${refId}-error` : undefined,
                        oninput: (event) => { refText = event.target.value; },
                    }),
                    refError ? h('p', { class: 'cs-help cs-help--warn', id: `${refId}-error`, role: 'alert' }, refError) : null)),
            h('p', { class: 'cs-footnote cs-footnote--flush' }, t('console.apply.complete_note')),
            notice ? h('p', { class: 'cs-help cs-help--warn', role: 'alert', id: 'console-apply-error' }, notice) : null,
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
                asked
                    ? approvalActions(asked, { body: t('console.approval.approve_policy'), done: decided, reload: load })
                    : [
                        h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', href: page('/console/apply'), 'data-action': 'edit' }, t('console.apply.edit')),
                        data.twoPerson.approverMissing
                            ? null
                            : button(t('console.apply.apply'), 'primary', 'md', { 'data-action': 'apply', onclick: (event) => submit(event.currentTarget) }),
                    ])));
    }

    load();
}

// ---------------------------------------------------------------- 03.05b

export function startApplyDone() {
    const root = document.getElementById('console-screen');
    const jobId = location.pathname.split('/').filter(Boolean).pop();
    let data = null;
    let polls = 0;

    // 뒤로 가기는 03.01 로(03.05a 에 다시 들어가 같은 적용을 보내지 않게)
    history.pushState({ console: 'apply-done' }, '', location.href);
    window.addEventListener('popstate', () => location.replace(page('/console/settings')));

    async function load(quiet = false) {
        if (!quiet) loading(root);
        try {
            data = await api('GET', `/settings/apply/jobs/${encodeURIComponent(jobId)}`);
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else if (error.status === 404) failed(root, t('console.apply.err_job'), null);
            else failed(root, t('console.apply.err_load'), () => load());
            return;
        }
        render();
        showFlash();
        if (data.state !== 'SUCCEEDED' && polls < 60) {
            polls += 1;
            setTimeout(() => load(true), 5000);
        }
    }

    function render() {
        const done = Boolean(data.activePolicyVersion);
        const versions = data.previousVersion
            ? t('console.apply.versions', { before: data.previousVersion, after: data.version })
            : t('console.apply.versions_first', { after: data.version });
        const targets = data.failed === null || data.failed === undefined
            ? t('console.apply.checking')
            : t('console.apply.targets', { failed: data.failed, pending: data.pending });
        ready(root,
            stepper(3),
            done
                ? banner('success', t('console.apply.done_banner_title', { version: data.activePolicyVersion }), t(doneBannerKey(data.activePolicyVersion), { version: data.activePolicyVersion }), { id: 'console-apply-state' })
                : banner('warning', t('console.apply.checking'), t('console.apply.pending'), { id: 'console-apply-state' }),
            section('console-apply-result', t('console.apply.section_result'),
                dl([
                    [t('console.apply.job'), data.jobNo, 'job'],
                    [t('console.apply.version'), versions, 'version'],
                    [t('console.apply.changes'), data.changes.map(changeText).join(', '), 'changes'],
                    [t('console.apply.target_results'), targets, 'targets'],
                    [t('console.apply.completed_at'), data.completedAt ? stamp(data.completedAt) : t('console.apply.checking'), 'completed'],
                ], 'cs-dl--160')),
            data.previousVersion
                ? h('section', { class: 'cs-card', 'aria-labelledby': 'console-apply-restore' },
                    h('h2', { class: 'cs-section-title', id: 'console-apply-restore' }, t('console.apply.section_restore')),
                    h('p', { class: 'cs-card__text' }, t('console.apply.restore_how', { version: data.previousVersion })),
                    h('p', { class: 'cs-card__text' }, t('console.apply.restore_keep')))
                : null,
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
                textLink(t('console.apply.current_link'), page('/console/settings')),
                textLink(t('console.apply.history_link'), page('/console/history')))));
    }

    load();
}
