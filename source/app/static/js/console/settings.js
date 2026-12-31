/**
 * ADM 03.01 병원 적용 설정
 *
 * 의료진 화면이 지금 따르는 값(적용 중인 설정)만 보인다. 설정 초안은 건수만 알리고 값에는 섞지 않는다.
 * 영역 하나를 읽지 못하면 그 행만 '불러오지 못함'으로 두고, 값이 없는 '미설정'과 구분한다.
 */

import { t } from '../i18n.js';
import { api, page } from './http.js';
import { badge, banner, button, failed, forbidden, h, loading, ready, showFlash, textLink } from './ui.js';
import { tiles } from './policy-ui.js';

const AREA_LABELS = {
    access: 'console.settings.area_access',
    review: 'console.settings.area_review',
    qa: 'console.settings.area_qa',
    intake: 'console.settings.area_intake',
    session: 'console.settings.area_session',
    retention: 'console.settings.area_retention',
    alerts: 'console.settings.area_alerts',
};

const STATUS = {
    APPLIED: ['console.settings.st_applied', 'success'],
    PARTIAL: ['console.settings.st_partial', 'warning'],
    UNSET: ['console.settings.st_unset', 'warning'],
    LOAD_FAILED: ['console.settings.st_failed', 'error'],
};

const PROFILE_LABELS = { scan: 'console.intake.scan', export: 'console.intake.export', bulk: 'console.intake.bulk' };

function statusBadge(status) {
    const [key, tone] = STATUS[status];
    return badge(t(key), tone);
}

function day(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** 값이 글자로만 들어가는 영역의 '내용' 문구 */
const DESCRIPTIONS = {
    access: 'console.settings.desc_access',
    session: 'console.settings.desc_session',
    retention: 'console.settings.desc_retention',
    alerts: 'console.settings.desc_alerts',
};

/** '내용' 칸. 적용 중인 값이 들어가는 영역은 그 값으로 쓴다 */
function content(area) {
    const s = area.summary || {};
    switch (area.key) {
    case 'review':
        if (!area.summary) return t('console.settings.desc_review');
        return t('console.settings.desc_review_value', {
            approval: t(s.reviewApproval ? 'console.policy.use' : 'console.policy.no_use'),
            resident: t(s.residentApprove ? 'console.review.have' : 'console.review.have_not'),
        });
    case 'qa':
        if (!area.summary) return t('console.settings.desc_qa');
        return t('console.settings.desc_qa_value', { value: t(s.qaDocSelect ? 'console.review.allow' : 'console.review.deny') });
    case 'intake': {
        if (!area.summary) return t('console.settings.desc_intake');
        const parts = [t('console.intake.direct'), ...s.profiles.map((p) => t(PROFILE_LABELS[p]))];
        return t('console.settings.desc_intake_value', { profiles: parts.join(', '), cutoff: s.cutoff });
    }
    default:
        return DESCRIPTIONS[area.key] ? t(DESCRIPTIONS[area.key]) : '';
    }
}

/** '현재 값' 칸: 상태 배지, 또는 글자로 보이는 영역(질문하기 · 세션)은 값 */
function current(area) {
    if (area.status === 'LOAD_FAILED') return statusBadge('LOAD_FAILED');
    const s = area.summary || {};
    if (area.key === 'qa') {
        if (!s.chatEnabled) return t('console.settings.qa_not_in_plan');
        return t(s.qaEnabled ? 'console.settings.qa_on' : 'console.settings.qa_off');
    }
    if (area.key === 'session') {
        return t('console.settings.session_value', { clinician: s.clinicianIdleMin, console: s.consoleIdleMin, warn: s.warnBeforeMin });
    }
    if (area.status === 'UNSET') {
        return h('span', { class: 'cs-cell-stack' }, statusBadge('UNSET'), h('span', { class: 'cs-help' }, t('console.settings.unset_help')));
    }
    if (area.status === 'PARTIAL') {
        return h('span', { class: 'cs-cell-stack' }, statusBadge('PARTIAL'), h('span', { class: 'cs-help' }, t('console.settings.partial_help')));
    }
    return statusBadge(area.status);
}

/** '/console/settings/review#qa' → 언어 쿼리를 붙인 주소 */
function target(screen) {
    const [path, hash] = screen.split('#');
    return page(path) + (hash ? `#${hash}` : '');
}

/** 표시 버전과 서버 버전을 견주는 간격. Figma 에 값이 없어 설정으로 뺀 값(Q-306) */
export const VERSION_CHECK_MS = 60000;

export function startSettings() {
    const root = document.getElementById('console-screen');
    let data = null;
    let changed = false;
    let checking = false;

    async function load(quiet = false) {
        if (!quiet) loading(root);
        try {
            data = await api('GET', '/settings');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.settings.err_load'), () => load());
            return;
        }
        render();
        if (!quiet) showFlash();
    }

    /** 03.01 예외 '표시 버전과 서버 버전 불일치': 안내를 보이고 최신 설정을 다시 불러온다 */
    async function checkVersion() {
        if (!data || checking || document.hidden) return;
        checking = true;
        try {
            const now = await api('GET', '/settings/version');
            if (now.policyVersion !== data.policyVersion) {
                changed = true;
                await load(true);
            }
        } catch {
            // 확인하지 못하면 다음 간격에 다시 본다. 보이는 값은 바꾸지 않는다
        } finally {
            checking = false;
        }
    }

    function top() {
        const attention = data.needsAttention.length > 0;
        return [
            changed ? banner('warning', t('console.settings.version_changed'), null, { id: 'console-settings-version' }) : null,
            banner('info', t('console.settings.banner_title'), t('console.settings.banner'), { id: 'console-settings-state' }),
            tiles([
                {
                    key: 'version',
                    label: t('console.settings.tile_current'),
                    value: data.policyVersion || '—',
                    note: data.appliedAt ? t('console.settings.applied_on', { date: day(data.appliedAt) }) : null,
                },
                data.draftCount > 0 && {
                    key: 'draft',
                    label: t('console.settings.tile_draft'),
                    value: t('console.settings.draft_count', { n: data.draftCount }),
                    note: t('console.settings.draft_note'),
                    link: data.can.edit ? textLink(t('console.settings.draft_link'), page('/console/apply')) : null,
                },
                attention && {
                    key: 'attention',
                    label: t('console.settings.tile_attention'),
                    value: t('console.settings.attention_value'),
                    note: t('console.settings.attention_note'),
                },
            ]),
            data.can.edit ? null : h('p', { class: 'cs-help', id: 'console-settings-readonly' }, t('console.settings.view_only')),
        ];
    }

    function areas() {
        const rows = data.areas.map((area) => h('tr', { dataset: { area: area.key, status: area.status } },
            h('th', { scope: 'row' }, t(AREA_LABELS[area.key])),
            h('td', {}, area.status === 'LOAD_FAILED'
                ? h('span', { class: 'cs-cell-stack' },
                    h('span', { class: 'cs-help cs-help--warn' }, t('console.settings.row_failed')),
                    button(t('console.state.retry'), 'secondary', 'xs', { 'data-action': 'retry', onclick: () => load() }))
                : content(area)),
            h('td', {}, current(area)),
            h('td', { class: 'cs-table__end' }, textLink(t('console.settings.view'), target(area.targetScreen)))));
        return h('section', { 'aria-labelledby': 'console-settings-areas' },
            h('h2', { class: 'cs-section-title', id: 'console-settings-areas' }, t('console.settings.section')),
            h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table', id: 'console-settings-table', 'aria-labelledby': 'console-settings-areas' },
                h('thead', {}, h('tr', {},
                    h('th', { scope: 'col' }, t('console.settings.col_area')),
                    h('th', { scope: 'col' }, t('console.settings.col_content')),
                    h('th', { scope: 'col' }, t('console.settings.col_current')),
                    h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.settings.col_link'))))),
                h('tbody', {}, rows))));
    }

    function render() {
        ready(root,
            ...top(),
            areas(),
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' }, textLink(t('console.settings.history_link'), page('/console/history')))));
    }

    load();
    setInterval(checkVersion, VERSION_CHECK_MS);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) checkVersion(); });
}

