/**
 * ADM 03.04 보존과 삭제 설정 · 03.04a 데이터별 보존 설정 편집
 *
 * 제품이 정해 둔 기본 기간은 없다. 기간이 없는 자료는 삭제하지 않고 계속 보관한다.
 * 03.04a 는 설정 초안만 저장한다. 의료진 화면과 삭제 판정은 03.05 에서 적용해야 바뀐다.
 */

import { t } from '../i18n.js';
import { autosave, settle } from './draft-autosave.js';
import { api, page, requestId } from './http.js';
import { badge, banner, button, failed, flash, forbidden, h, loading, ready, showFlash, textLink, whenReleased } from './ui.js';
import { UNIT_NAMES, anchorLabel, classLabel, copy, guardLeave, same, tiles, unitPeriod } from './policy-ui.js';

export { anchorLabel, classLabel };

export const CLASSES = ['ORIGINAL', 'AI_RESULT', 'CHAT', 'REVIEW_DRAFT', 'APPROVED', 'ACCESS_LOG', 'PERMISSION_LOG', 'OUTPUT_LOG', 'BACKUP'];
const UNITS = ['DAY', 'MONTH', 'YEAR'];
/** 03.04 ⑤ 표 7행 이름(retention.GROUPS 순서) */
const ROW_LABELS = [
    'console.retention.row_0',
    'console.retention.row_1',
    'console.retention.row_2',
    'console.retention.row_3',
    'console.retention.row_4',
    'console.retention.row_5',
    'console.retention.row_6',
];

/** 03.04 ⑤ 표 7행의 비고. 없으면 입력 여부로 고른다 */
const ROW_NOTES = {
    ACCESS_LOG: 'console.retention.note_access',
    PERMISSION_LOG: 'console.retention.note_permission',
    BACKUP: 'console.retention.note_backup',
};

/** 5년 · 30일 · 6개월. 기간이 없으면 '기간 없음' */
export function periodText(item) {
    if (!item || item.duration === null || item.duration === undefined) return t('console.retention.no_period');
    return unitPeriod(item.unit, item.duration);
}

/** 03.04 ② · 03.08 ② 탭: 보존 설정 | 삭제 요청 */
export function retentionTabs(current, showDeletions) {
    const tab = (key, href, label) => (key === current
        ? h('span', { class: 'cs-tab', 'aria-current': 'page' }, label)
        : h('a', { class: 'cs-tab', href }, label));
    return h('nav', { class: 'cs-tabs', 'aria-label': t('console.retention.tabs') },
        tab('retention', page('/console/retention'), t('console.retention.tab_settings')),
        showDeletions ? tab('deletions', page('/console/deletions'), t('console.retention.tab_deletions')) : null);
}

function stateBadge(state) {
    return state === 'SET'
        ? badge(t('console.retention.st_set'), 'success')
        : badge(t('console.retention.st_unset'), 'warning');
}

// ---------------------------------------------------------------- 03.04

export function startRetention() {
    const root = document.getElementById('console-screen');
    let view = null;

    async function load() {
        loading(root);
        try {
            view = await api('GET', '/settings/retention');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.retention.err_load'), load);
            return;
        }
        render();
        showFlash();
    }

    const byClass = () => Object.fromEntries(view.dataClasses.map((c) => [c.class, c]));

    function stateBanners() {
        const out = [];
        if (view.status === 'PARTIAL') {
            out.push(banner('warning', t('console.retention.banner_partial'), t('console.retention.banner_unset'), { id: 'console-retention-state' }));
        } else if (view.status === 'UNSET') {
            out.push(banner('warning', t('console.settings.st_unset'), t('console.retention.banner_unset'), { id: 'console-retention-state' }));
        }
        if (view.edit.state === 'draft') {
            out.push(banner('info', t('console.policy.banner_draft_title'), t('console.policy.banner_draft'), { id: 'console-retention-draft' }));
        }
        return out;
    }

    function topTiles() {
        const c = byClass();
        const allSet = (names) => names.every((n) => c[n].state === 'SET');
        const first = ['ORIGINAL', 'AI_RESULT'];
        const second = ['APPROVED', 'ACCESS_LOG'];
        return tiles([
            {
                key: 'original',
                label: t('console.retention.tile_original'),
                value: allSet(first) ? (same(c.ORIGINAL.duration, c.AI_RESULT.duration) && c.ORIGINAL.unit === c.AI_RESULT.unit ? periodText(c.ORIGINAL) : t('console.retention.mixed')) : t('console.retention.no_period'),
                note: allSet(first) ? t('console.retention.hospital_value') : t('console.retention.input_needed'),
            },
            {
                key: 'approved',
                label: t('console.retention.tile_approved'),
                value: t('console.retention.tile_approved_value'),
                note: allSet(second) ? t('console.retention.hospital_value') : t('console.retention.input_needed'),
            },
            {
                key: 'backup',
                label: t('console.retention.tile_backup'),
                value: t('console.retention.tile_backup_value'),
                note: t('console.retention.tile_backup_note'),
            },
        ]);
    }

    function rowsTable() {
        const rows = view.rows.map((row, index) => {
            const first = row.classes[0];
            const set = row.state === 'SET';
            let period = t('console.retention.no_period');
            if (set) period = row.duration === 'MIXED' ? t('console.retention.mixed') : periodText(row.duration);
            const note = ROW_NOTES[first] ? t(ROW_NOTES[first]) : t(set ? 'console.retention.hospital_value' : 'console.retention.input_needed');
            return h('tr', { dataset: { row: String(index), state: row.state } },
                h('th', { scope: 'row' }, t(ROW_LABELS[index])),
                h('td', {}, period),
                h('td', {}, stateBadge(row.state)),
                h('td', {}, note));
        });
        // 표 제목은 와이어에 없어 화면 낭독기에만 읽힌다
        return h('section', { 'aria-labelledby': 'console-retention-table' },
            h('h2', { class: 'cs-sr-only', id: 'console-retention-table' }, t('console.retention.section')),
            h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-table--rows', id: 'console-retention-rows', 'aria-labelledby': 'console-retention-table' },
                h('thead', {}, h('tr', {},
                    h('th', { scope: 'col' }, t('console.retention.col_data')),
                    h('th', { scope: 'col' }, t('console.retention.col_period')),
                    h('th', { scope: 'col' }, t('console.retention.col_state')),
                    h('th', { scope: 'col' }, t('console.retention.col_note')))),
                h('tbody', {}, rows))),
            h('p', { class: 'cs-footnote', id: 'console-retention-legal' }, t('console.retention.legal')));
    }

    function purgeConfirm() {
        return h('section', { 'aria-labelledby': 'console-retention-confirm' },
            h('h2', { class: 'cs-section-title', id: 'console-retention-confirm' }, t('console.retention.confirm_title')),
            confirmOptions(view.purgeConfirm, null, true, view.twoPersonApproval),
            // 2인 승인은 03.10 ⑮ 에서 바꾸고 여기서는 지금 값만 보인다(⑫-1)
            h('p', { class: 'cs-footnote' }, t('console.retention.basis_note')));
    }

    function render() {
        const items = [];
        if (view.can.deletions) items.push(textLink(t('console.retention.deletions_link'), page('/console/deletions')));
        items.push(view.can.edit
            ? h('a', { class: 'cs-btn cs-btn--primary cs-btn--md', href: page('/console/retention/edit'), 'data-action': 'edit' }, t('console.retention.edit'))
            : button(t('console.retention.edit'), 'secondary', 'md', { disabled: true, 'data-action': 'edit' }));
        ready(root,
            retentionTabs('retention', view.can.deletions),
            ...stateBanners(),
            topTiles(),
            rowsTable(),
            purgeConfirm(),
            view.can.edit ? null : h('p', { class: 'cs-help', id: 'console-retention-readonly' }, t('console.settings.view_only')),
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' }, items)));
    }

    load();
}

/** 완전 삭제 전 확인(병원 설정): 사용 안 함(기본) / 사용 */
function confirmOptions(checked, onchange, disabled, twoPerson) {
    const option = (value, title, desc) => h('label', { class: 'cs-option cs-option--block' },
        h('input', {
            type: 'radio', name: 'purgeConfirm', value: String(value), checked: checked === value, disabled,
            onchange: onchange ? () => onchange(value) : undefined,
        }),
        h('span', {}, h('span', { class: 'cs-option__label' }, title), h('span', { class: 'cs-settings__desc' }, desc)));
    return h('div', { class: 'cs-options cs-options--stack', role: 'radiogroup', 'aria-label': t('console.retention.confirm_title'), dataset: { item: 'purgeConfirm' } },
        option(false, t('console.retention.confirm_off'), t('console.retention.confirm_off_desc')),
        option(true, t('console.retention.confirm_on'), t('console.retention.confirm_on_desc', { state: t(twoPerson ? 'console.policy.use' : 'console.policy.no_use') })));
}

// ---------------------------------------------------------------- 03.04a

export function startRetentionEdit() {
    const root = document.getElementById('console-screen');
    let view = null;
    let form = null;
    let original = null;
    let selected = 'ORIGINAL';
    let notice = null;
    let tried = false;

    const dirty = () => Boolean(form) && !same(form, original);
    const go = guardLeave(dirty);
    // 00.03 ⑥ 설정 초안 자동 저장(K-16). 화면에서 먼저 보는 오류가 있으면 저장하지 않는다
    autosave({
        dirty,
        ready: () => Boolean(view && view.can.edit && form) && !CLASSES.some((name) => problems()[name]),
        save: () => save(null),
    });

    async function load() {
        loading(root);
        try {
            view = await api('GET', '/settings/retention');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.retention.err_load'), load);
            return;
        }
        if (!view.can.edit) {
            forbidden(root);
            return;
        }
        form = {
            classes: Object.fromEntries(CLASSES.map((name) => {
                const item = view.edit.classes[name];
                return [name, {
                    anchorEvent: item.anchorEvent,
                    duration: item.duration,
                    unit: item.unit,
                    retentionBasis: item.basis || '',
                    approvalRef: item.approvalRef || '',
                }];
            })),
            purgeConfirm: view.edit.purgeConfirm,
        };
        original = copy(form);
        render();
        showFlash();
    }

    /** 화면에서 먼저 보는 오류. 서버도 같은 규칙으로 422 를 낸다 */
    function problems() {
        const found = {};
        for (const name of CLASSES) {
            const item = form.classes[name];
            if (item.duration !== null && (!Number.isInteger(item.duration) || item.duration <= 0)) {
                found[name] = { field: 'duration', text: t('console.retention.err_duration') };
            } else if (item.duration !== null && !item.retentionBasis.trim()) {
                found[name] = { field: 'basis', text: t('console.retention.err_basis') };
            }
        }
        return found;
    }

    /** 입력하는 동안 저장 버튼만 맞춘다. 화면 전체는 입력칸을 벗어날 때 다시 그린다 */
    function syncSave() {
        const save = root.querySelector('[data-action=save]');
        if (save) save.disabled = !dirty();
    }

    function fields(errors) {
        const item = form.classes[selected];
        const error = tried ? errors[selected] : null;
        const field = (id, label, control, err) => h('div', { class: 'cs-field' },
            h('label', { class: 'cs-field__label', for: id }, label),
            control,
            err ? h('p', { class: 'cs-help cs-help--warn', id: `${id}-error`, role: 'alert' }, err) : null);
        const durationError = error?.field === 'duration' ? error.text : null;
        const basisError = error?.field === 'basis' ? error.text : null;
        return h('section', { 'aria-labelledby': 'console-retention-edit-fields' },
            h('h2', { class: 'cs-sr-only', id: 'console-retention-edit-fields' }, t('console.retention.edit_title')),
            h('div', { class: 'cs-form cs-form--grid' },
                field('console-retention-class', t('console.retention.field_class'),
                    h('select', { class: 'cs-select', id: 'console-retention-class', onchange: (event) => { selected = event.target.value; render(); } },
                        CLASSES.map((name) => h('option', { value: name, selected: name === selected }, classLabel(name))))),
                field('console-retention-anchor', t('console.retention.field_anchor'),
                    h('select', { class: 'cs-select', id: 'console-retention-anchor', onchange: (event) => { item.anchorEvent = event.target.value; render(); } },
                        view.anchors[selected].map((anchor) => h('option', { value: anchor, selected: anchor === item.anchorEvent }, anchorLabel(anchor))))),
                h('div', { class: 'cs-field' },
                    h('label', { class: 'cs-field__label', for: 'console-retention-duration' }, t('console.retention.field_period')),
                    h('div', { class: 'cs-period' },
                        h('input', {
                            class: 'cs-input', id: 'console-retention-duration', type: 'number', inputmode: 'numeric', min: 1, step: 1,
                            placeholder: t('console.retention.no_period'), value: item.duration === null ? '' : String(item.duration),
                            'aria-invalid': durationError ? 'true' : undefined,
                            'aria-describedby': durationError ? 'console-retention-duration-error' : undefined,
                            oninput: (event) => {
                                const raw = event.target.value.trim();
                                item.duration = raw === '' ? null : Number(raw);
                                syncSave();
                            },
                            onchange: () => whenReleased(render),
                        }),
                        h('select', { class: 'cs-select', id: 'console-retention-unit', 'aria-label': t('console.retention.field_unit'), onchange: (event) => { item.unit = event.target.value; render(); } },
                            UNITS.map((unit) => h('option', { value: unit, selected: unit === item.unit }, t(UNIT_NAMES[unit]))))),
                    durationError ? h('p', { class: 'cs-help cs-help--warn', id: 'console-retention-duration-error', role: 'alert' }, durationError) : null),
                h('div', { class: 'cs-field' },
                    h('label', { class: 'cs-field__label', for: 'console-retention-basis' }, t('console.retention.field_basis')),
                    h('div', { class: 'cs-period' }, h('input', {
                        class: 'cs-input', id: 'console-retention-basis', maxlength: 200, placeholder: t('console.retention.basis_placeholder'),
                        value: item.retentionBasis, 'aria-invalid': basisError ? 'true' : undefined,
                        'aria-describedby': basisError ? 'console-retention-basis-error' : undefined,
                        oninput: (event) => { item.retentionBasis = event.target.value; syncSave(); },
                        onchange: () => whenReleased(render),
                    }),
                    h('input', {
                        class: 'cs-input', id: 'console-retention-ref', maxlength: 64, placeholder: t('console.retention.ref_placeholder'),
                        'aria-label': t('console.retention.field_ref'), value: item.approvalRef,
                        oninput: (event) => { item.approvalRef = event.target.value; syncSave(); },
                    })),
                    basisError ? h('p', { class: 'cs-help cs-help--warn', id: 'console-retention-basis-error', role: 'alert' }, basisError) : null)));
    }

    /** ⑦ ⑧ ⑨ 따로 정한 기간 적용: 종류마다 따로 설정, 보존 잠금 우선, 백업 만료 방식 안내 */
    function each() {
        return h('section', { class: 'cs-card', id: 'console-retention-notes', 'aria-labelledby': 'console-retention-each' },
            h('h2', { class: 'cs-section-title', id: 'console-retention-each' }, t('console.retention.each_title')),
            h('p', { class: 'cs-card__text' }, t('console.retention.each_body')),
            h('p', { class: 'cs-card__text' }, t('console.retention.lock_note')),
            h('p', { class: 'cs-card__text' }, t('console.retention.backup_note')));
    }

    /**
     * ⑫ 지금 적용 중인 기간(읽기 전용): 9종의 현재 적용 값. 고치는 중인 값이나 설정 초안이 아니라
     * 적용된 값을 보이고, 바꾸려면 위 선택 칸으로 고친다(Q-118)
     */
    function applied() {
        const byName = Object.fromEntries(view.dataClasses.map((c) => [c.class, c]));
        const text = (item) => (!item || item.duration === null || item.duration === undefined
            ? t('console.retention.no_period')
            : t('console.retention.applied_period', { period: unitPeriod(item.unit, item.duration), anchor: anchorLabel(item.anchorEvent) }));
        const rows = CLASSES.map((name) => h('tr', { dataset: { item: name, current: String(name === selected) } },
            h('th', { scope: 'row' }, classLabel(name)),
            h('td', {}, text(byName[name]))));
        return h('section', { 'aria-labelledby': 'console-retention-applied' },
            h('h2', { class: 'cs-section-title', id: 'console-retention-applied' }, t('console.retention.applied_title')),
            h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-settings cs-settings--facts', 'aria-labelledby': 'console-retention-applied' },
                h('tbody', {}, rows))));
    }

    async function save(trigger) {
        const auto = !trigger;
        if (!auto) {
            tried = true;
            const errors = problems();
            const first = CLASSES.find((name) => errors[name]);
            if (first) {
                selected = first;
                render();
                return;
            }
            trigger.disabled = true;
        }
        const sent = copy(form);
        try {
            const saved = await api('PUT', '/settings/retention', {
                classes: CLASSES.map((name) => ({
                    dataClass: name,
                    anchorEvent: form.classes[name].anchorEvent,
                    duration: form.classes[name].duration,
                    unit: form.classes[name].unit,
                    retentionBasis: form.classes[name].retentionBasis.trim(),
                    approvalRef: form.classes[name].approvalRef.trim(),
                })),
                purgeConfirm: form.purgeConfirm,
                expectedVersion: view.edit.version,
                requestId: requestId(),
            });
            if (auto) {
                // 자동 저장은 화면을 떠나지 않는다. 보낸 값을 기준으로 바뀐 것을 다시 센다
                view = saved;
                original = sent;
                notice = null;
                settle(root, render, dirty);
                return;
            }
            go.release();
            flash(t('console.policy.saved'));
            location.assign(page('/console/apply'));
        } catch (error) {
            if (error.status === 409) notice = t('console.retention.err_conflict');
            else if (error.code === 'RETENTION_DURATION_INVALID') notice = t('console.retention.err_duration');
            else if (error.code === 'RETENTION_BASIS_REQUIRED') notice = t('console.retention.err_basis');
            else notice = t('console.policy.err_save');
            if (auto) settle(root, render, dirty);
            else render();
        }
    }

    function render() {
        const errors = problems();
        const unset = CLASSES.some((name) => form.classes[name].duration === null);
        ready(root,
            unset ? banner('warning', t('console.retention.edit_banner_title'), t('console.retention.edit_banner'), { id: 'console-retention-state' }) : null,
            view.edit.state === 'draft' ? banner('info', t('console.policy.banner_draft_title'), t('console.policy.banner_draft'), { id: 'console-retention-draft' }) : null,
            fields(errors),
            h('p', { class: 'cs-footnote' }, t('console.retention.edit_intro'), ' ', t('console.retention.input_note')),
            each(),
            h('section', { 'aria-labelledby': 'console-retention-confirm' },
                h('h2', { class: 'cs-section-title', id: 'console-retention-confirm' }, t('console.retention.confirm_title')),
                confirmOptions(form.purgeConfirm, (value) => { form.purgeConfirm = value; render(); }, false, view.twoPersonApproval)),
            applied(),
            notice ? h('p', { class: 'cs-help cs-help--warn', role: 'alert', id: 'console-retention-error' }, notice) : null,
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
                button(t('console.common.cancel'), 'secondary', 'md', { 'data-action': 'cancel', onclick: () => go(page('/console/retention')) }),
                button(t('console.policy.save'), 'primary', 'md', { 'data-action': 'save', disabled: !dirty(), onclick: (event) => save(event.currentTarget) }))));
    }

    load();
}
