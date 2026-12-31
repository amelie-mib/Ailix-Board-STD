/**
 * 의료진 서비스 v2.1.0 진입점. body[data-screen] 으로 화면 모듈을 고른다.
 * 공통 틀(01.01 계정 정보 패널, 헤더 로그아웃, 02.03a 경고, 02.03 만료)은 session.js 가 붙인다.
 */

import { startSession } from './session.js';

const SCREENS = {
    'ui-preview': () => import('./preview.js'),
    unavailable: () => import('./unavailable.js'),
    cases: () => import('./cases.js'),
    deleted: () => import('./deleted.js'),
    intake: () => import('./intake.js'),
    receipts: () => import('./receipts.js'),
    patient: () => import('./patient.js'),
    remove: () => import('./remove.js'),
    summary: () => import('./summary.js'),
    failures: () => import('./failures.js'),
    document: () => import('./document.js'),
    review: () => import('./review.js'),
    approval: () => import('./approval.js'),
    reprocess: () => import('./reprocess.js'),
    compare: () => import('./compare.js'),
    history: () => import('./history.js'),
    print: () => import('./print.js'),
    export: () => import('./export.js'),
    chat: () => import('./chat.js'),
};

async function start() {
    const screen = document.body.dataset.screen;
    // 미리보기는 합성 사용자라 서버 세션을 묻지 않는다
    if (screen !== 'ui-preview') await startSession();
    const load = SCREENS[screen];
    if (!load) return;
    const module = await load();
    module.mount(document.getElementById('cl-panel'));
}

start();
