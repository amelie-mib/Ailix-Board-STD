/**
 * ADM 03.03 검토, 승인, 결과 활용
 *
 * 검토와 승인을 끄면 승인본이 없어 복사 · 인쇄 · 파일 저장도 끈다(서버도 422 로 막는다).
 * 질문 기능은 설치 설정 chatEnabled 가 켜진 제품 구성에서만 고를 수 있고, 같은 문서 다시 처리는 조회만 한다.
 */

import { t } from '../i18n.js';
import { autosave, settle } from './draft-autosave.js';
import { api, page, requestId } from './http.js';
import { banner, button, failed, flash, forbidden, h, loading, ready, showFlash, textLink } from './ui.js';
import { bool, copy, fixed, guardLeave, problemText, radios, readonlyNote, row, same, table, tiles } from './policy-ui.js';

const CHANNELS = ['copy', 'print', 'export'];
// 채널 → [설치 값 이름, 잠금 문구]. 설치 값이 꺼진 채널은 바꿀 수 없다
const INSTALL_LOCKS = {
    print: ['printInstalled', 'console.channels.print_locked'],
    export: ['exportInstalled', 'console.channels.export_locked'],
};

function useOptions() {
    return [[true, t('console.policy.use')], [false, t('console.policy.no_use')]];
}

function allowOptions() {
    return [[true, t('console.review.allow')], [false, t('console.review.deny')]];
}

function outputs(value) {
    const allowed = CHANNELS.filter((c) => value.channels[c]).map((c) => t(`console.review.${c}`));
    const denied = CHANNELS.filter((c) => !value.channels[c]).map((c) => t(`console.review.${c}`));
    const parts = [];
    if (allowed.length) parts.push(`${allowed.join(', ')} ${t('console.review.allow')}`);
    if (denied.length) parts.push(`${denied.join(', ')} ${t('console.review.deny')}`);
    return parts.join(', ');
}

export function startSettingsReview() {
    const root = document.getElementById('console-screen');
    let view = null;
    let form = null;
    let notice = null;

    const chat = () => view.install.chatEnabled;
    function body() {
        const channels = form.reviewApproval ? { ...form.channels } : { copy: false, print: false, export: false };
        return {
            reviewApproval: form.reviewApproval,
            approverDefault: { specialist: true, resident: form.approverDefault.resident },
            channels,
            sourceUnverifiedBlock: form.sourceUnverifiedBlock,
            qaEnabled: chat() ? form.qaEnabled : false,
            qaDocSelect: form.qaDocSelect,
            reopenReasonRequired: form.reopenReasonRequired,
        };
    }
    function baseline() {
        const value = view.value;
        return {
            reviewApproval: value.reviewApproval,
            approverDefault: { specialist: true, resident: value.approverDefault.resident },
            channels: value.reviewApproval ? { ...value.channels } : { copy: false, print: false, export: false },
            sourceUnverifiedBlock: value.sourceUnverifiedBlock,
            qaEnabled: chat() ? value.qaEnabled : false,
            qaDocSelect: value.qaDocSelect,
            reopenReasonRequired: value.reopenReasonRequired,
        };
    }
    const dirty = () => Boolean(view && form) && !same(body(), baseline());
    const go = guardLeave(dirty);
    // 00.03 ⑥ 설정 초안 자동 저장(K-16)
    autosave({ dirty, ready: () => Boolean(view && view.can.edit), save: () => save(null) });

    async function load() {
        loading(root);
        try {
            view = await api('GET', '/settings/review');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.policy.err_load'), load);
            return;
        }
        form = copy(view.value);
        notice = null;
        render();
        showFlash();
        if (location.hash === '#qa') document.querySelector('[data-item="qaEnabled"]')?.scrollIntoView();
    }

    const changed = (get) => !same(get(form), get(view.applied));

    function rows() {
        const off = !view.can.edit;
        const locked = !form.reviewApproval;
        // 설치 값에서 인쇄 · 파일 저장이 꺼져 있으면 그 채널 허용은 보기만 한다
        const installOff = (channel) => INSTALL_LOCKS[channel] && view.install[INSTALL_LOCKS[channel][0]] === false;
        const set = (fn) => (value) => { fn(value); render(); };
        const list = [
            row(t('console.review.approval'), t('console.review.approval_desc'),
                radios('reviewApproval', useOptions(), form.reviewApproval, set((v) => { form.reviewApproval = bool(v); }), { disabled: off, label: t('console.review.approval') }),
                { changed: changed((v) => v.reviewApproval), key: 'reviewApproval' }),
            row(t('console.review.resident'), t('console.review.resident_desc'), [
                radios('resident', [[true, t('console.review.have')], [false, t('console.review.have_not')]], form.approverDefault.resident,
                    set((v) => { form.approverDefault.resident = bool(v); }), { disabled: off, label: t('console.review.resident') }),
            ], { changed: changed((v) => v.approverDefault.resident), key: 'resident' }),
            ...CHANNELS.map((channel) => row(t(`console.review.${channel}`), null, [
                // 설치 값에서 꺼진 채널은 '허용 안 함'으로 보이기만 한다. 저장 값(form)은 그대로 보낸다
                radios(`channel-${channel}`, allowOptions(), locked || installOff(channel) ? false : form.channels[channel],
                    set((v) => { form.channels[channel] = bool(v); }), { disabled: off || locked || installOff(channel), label: t(`console.review.${channel}`) }),
                locked && channel === 'export' ? h('span', { class: 'cs-help cs-help--warn', id: 'console-review-lock' }, t('console.review.lock')) : null,
                !locked && installOff(channel) ? h('span', { class: 'cs-help cs-help--warn', id: `console-review-${channel}-locked` }, t(INSTALL_LOCKS[channel][1])) : null,
            ], { changed: changed((v) => v.reviewApproval && v.channels[channel]), key: `channels.${channel}` })),
        ];
        list.push(
            row(t('console.review.source_block'), t('console.review.source_block_desc'),
                radios('sourceBlock', useOptions(), form.sourceUnverifiedBlock,
                    set((v) => { form.sourceUnverifiedBlock = bool(v); }), { disabled: off, label: t('console.review.source_block') }),
                { changed: changed((v) => v.sourceUnverifiedBlock), key: 'sourceUnverifiedBlock' }),
            row(t('console.review.approved_only'), null, fixed(t('console.review.approved_only_value')), { key: 'approvedOnly' }),
            row(t('console.review.before_approval'), null, h('p', { class: 'cs-muted' }, t('console.review.before_approval_value')), { key: 'beforeApproval' }),
            row(t('console.review.qa'), t('console.review.qa_desc'),
                chat()
                    ? radios('qaEnabled', useOptions(), form.qaEnabled, set((v) => { form.qaEnabled = bool(v); }), { disabled: off, label: t('console.review.qa') })
                    : h('p', { class: 'cs-muted' }, t('console.review.qa_not_in_plan')),
                { changed: chat() && changed((v) => v.qaEnabled), key: 'qaEnabled' }),
        );
        if (chat()) {
            list.push(row(t('console.review.qa_doc'), t('console.review.qa_doc_desc'),
                radios('qaDocSelect', allowOptions(), form.qaDocSelect, set((v) => { form.qaDocSelect = bool(v); }), { disabled: off || !form.qaEnabled, label: t('console.review.qa_doc') }),
                { changed: changed((v) => v.qaDocSelect), key: 'qaDocSelect' }));
        }
        list.push(
            row(t('console.review.reopen'), t('console.review.reopen_desc'),
                radios('reopen', [[false, t('console.review.optional')], [true, t('console.review.required')]], form.reopenReasonRequired,
                    set((v) => { form.reopenReasonRequired = bool(v); }), { disabled: off, label: t('console.review.reopen') }),
                { changed: changed((v) => v.reopenReasonRequired), key: 'reopenReasonRequired' }),
            row(t('console.review.reprocess'), t('console.review.reprocess_desc'), [
                radios('reprocess', useOptions(), view.install.reprocessEnabled, () => {}, { disabled: true, label: t('console.review.reprocess') }),
                h('span', { class: 'cs-help' }, t('console.review.reprocess_note')),
            ], { key: 'reprocess' }),
        );
        return list;
    }

    async function save(trigger) {
        if (trigger) trigger.disabled = true;
        try {
            view = await api('PUT', '/settings/review', { ...body(), expectedVersion: view.version, requestId: requestId() });
            notice = null;
            if (!trigger) {
                settle(root, render, dirty);
                return;
            }
            form = copy(view.value);
            flash(t('console.policy.saved'));
            render();
            showFlash();
        } catch (error) {
            notice = error.status === 409 ? t('console.scope.err_conflict') : problemText(error, t('console.policy.err_save'));
            if (trigger) render();
            else settle(root, render, dirty);
        }
    }

    function top() {
        let state;
        if (view.neverApplied && view.state !== 'draft') state = banner('neutral', t('console.review.banner_example_title'), t('console.review.banner_example'), { id: 'console-policy-state' });
        else if (view.state === 'draft') state = banner('info', t('console.policy.banner_draft_title'), t('console.policy.banner_draft'), { id: 'console-policy-state' });
        else state = banner('neutral', t('console.policy.banner_applied_title'), t('console.policy.banner_applied'), { id: 'console-policy-state' });
        const value = view.value;
        return [
            state,
            tiles([
                { key: 'approval', label: t('console.review.tile_approval'), value: t(value.reviewApproval ? 'console.policy.use' : 'console.policy.no_use') },
                {
                    key: 'approver',
                    label: t('console.review.tile_approver'),
                    value: t('console.review.tile_approver_value', { resident: t(value.approverDefault.resident ? 'console.review.have' : 'console.review.have_not') }),
                },
                { key: 'outputs', label: t('console.review.tile_outputs'), value: outputs(value) },
            ]),
            readonlyNote(view),
        ];
    }

    function bottom() {
        const items = [textLink(t('console.review.channels_link'), page('/console/settings/channels'))];
        if (view.can.edit && view.can.apply) {
            items.push(button(t('console.policy.review_apply'), 'secondary', 'md', { 'data-action': 'review', onclick: () => go(page('/console/apply')) }));
        }
        if (view.can.edit) {
            items.push(button(t('console.policy.save'), 'primary', 'md', { 'data-action': 'save', disabled: !dirty(), onclick: (event) => save(event.currentTarget) }));
        }
        return h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' }, items));
    }

    function render() {
        ready(root,
            ...top(),
            table(t('console.review.title'), null, rows(), 'cs-settings--intake'),
            h('p', { class: 'cs-footnote' }, t('console.review.footnote')),
            notice ? h('p', { class: 'cs-help cs-help--warn', role: 'alert', id: 'console-policy-error' }, notice) : null,
            bottom());
    }

    load();
}
