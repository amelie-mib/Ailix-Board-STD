/**
 * 운영콘솔 v2.1.0 진입점. body 의 data-screen 으로 화면 모듈을 고른다.
 */

import { startAccountEdit } from './account-edit.js';
import { startAlert } from './alert.js';
import { startOverview } from './overview.js';
import { startUsage } from './usage.js';
import { startAccountNew } from './account-new.js';
import { startAccounts } from './accounts.js';
import { startEnter, startLogin } from './entry.js';
import { startRoles } from './roles.js';
import { startAccessStop } from './access-stop.js';
import { startApply, startApplyConfirm, startApplyDone } from './apply.js';
import { startConflict } from './conflict.js';
import { startDeletion, startDeletions } from './deletions.js';
import { startHistory } from './history.js';
import { startJob, startJobs, startReprocess } from './jobs.js';
import { startQueue } from './queue.js';
import { startErrors } from './errors.js';
import { startAlertRules, startHealth, startHealthDetail } from './health.js';
import { startAudit, startAuditExport, startAuditFile } from './audit.js';
import { startNotices } from './notices.js';
import { startIncidents } from './incidents.js';
import { startBundle } from './bundle.js';
import { startVendor } from './vendor.js';
import { startBackupPolicy, startBackups, startLicense, startOperation, startRestore, startSetup, startUpdate, startUpdateApply } from './system.js';
import { startRetention, startRetentionEdit } from './retention.js';
import { startFolders } from './folders.js';
import { startIntake } from './intake.js';
import { startReassign } from './reassign.js';
import { startSettings } from './settings.js';
import { startSettingsAccess } from './settings-access.js';
import { startSettingsChannels } from './settings-channels.js';
import { startSettingsReview } from './settings-review.js';
import { startSettingsSession } from './settings-session.js';
import { startShell } from './shell.js';

const SCREENS = {
    login: startLogin,
    enter: startEnter,
    overview: startOverview,
    alert: startAlert,
    usage: startUsage,
    accounts: startAccounts,
    'account-new': startAccountNew,
    'account-edit': startAccountEdit,
    roles: startRoles,
    'access-stop': startAccessStop,
    reassign: startReassign,
    intake: startIntake,
    folders: startFolders,
    settings: startSettings,
    'settings-access': startSettingsAccess,
    'settings-review': startSettingsReview,
    'settings-channels': startSettingsChannels,
    'settings-session': startSettingsSession,
    apply: startApply,
    'apply-confirm': startApplyConfirm,
    'apply-done': startApplyDone,
    retention: startRetention,
    'retention-edit': startRetentionEdit,
    deletions: startDeletions,
    deletion: startDeletion,
    conflict: startConflict,
    history: startHistory,
    jobs: startJobs,
    job: startJob,
    reprocess: startReprocess,
    queue: startQueue,
    errors: startErrors,
    health: startHealth,
    'health-detail': startHealthDetail,
    'alert-rules': startAlertRules,
    audit: startAudit,
    'audit-export': startAuditExport,
    'audit-file': startAuditFile,
    notices: startNotices,
    incidents: startIncidents,
    bundle: startBundle,
    vendor: startVendor,
    license: startLicense,
    backups: startBackups,
    'backup-policy': startBackupPolicy,
    restore: startRestore,
    update: startUpdate,
    'update-apply': startUpdateApply,
    setup: startSetup,
    operation: startOperation,
};

startShell();
SCREENS[document.body.dataset.screen]?.();
