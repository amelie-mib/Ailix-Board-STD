/**
 * 문서 유형 9개(12-15 PO B안). 화면에서 유형 값과 순서를 읽는 곳은 여기 한 곳이다(공용).
 * 서버 app/services/mediup/doc_types.py 와 같은 목록이다(tests/clinician/test_doc_types.py 가 맞춘다).
 * 화면 이름은 i18n mediup.doctype.{값}, 유형 안내(04.07 화면 F)의 '이 유형에 들어가는 문서'는
 * mediup.doctype_members.{값}. 목록 밖 값과 값 없음은 그 밖의 진료기록으로 본다[PO 기본값].
 */

import { t } from './i18n.js';

export const OTHER = 'other';
export const CLINICAL_OTHER = 'clinical_other';

// 값 → [화면 이름, 이 유형에 들어가는 문서] i18n 키. 적은 순서가 04.07 ⑨-1 유형별 묶음 순서다
const KEYS = {
    referral_letter: ['mediup.doctype.referral_letter', 'mediup.doctype_members.referral_letter'],
    medical_opinion: ['mediup.doctype.medical_opinion', 'mediup.doctype_members.medical_opinion'],
    outpatient_note: ['mediup.doctype.outpatient_note', 'mediup.doctype_members.outpatient_note'],
    discharge_summary: ['mediup.doctype.discharge_summary', 'mediup.doctype_members.discharge_summary'],
    operative_note: ['mediup.doctype.operative_note', 'mediup.doctype_members.operative_note'],
    lab_result: ['mediup.doctype.lab_result', 'mediup.doctype_members.lab_result'],
    imaging_report: ['mediup.doctype.imaging_report', 'mediup.doctype_members.imaging_report'],
    clinical_other: ['mediup.doctype.clinical_other', 'mediup.doctype_members.clinical_other'],
    other: ['mediup.doctype.other', 'mediup.doctype_members.other'],
};

export const DOC_TYPES = Object.keys(KEYS);

export function canonicalType(value) {
    return Object.hasOwn(KEYS, value) ? value : CLINICAL_OTHER;
}

export function typeName(value) {
    return t(KEYS[canonicalType(value)][0]);
}

export function typeMembers(value) {
    return t(KEYS[canonicalType(value)][1]);
}

/** 요약 대상 유형인가(other 만 아님) */
export function summarizedType(value) {
    return canonicalType(value) !== OTHER;
}
