import { useEffect, useRef, useState } from 'react';
import { Button, Icon } from '../../shared/components';
import { ManageDrawer, StatusPill } from '../../manage';
import { cn } from '../../shared/utils/classNames';
import { ImpactForm } from '../../video-viewer/components/community-impact/AddImpactDialog';
import '../../video-viewer/components/community-impact/AddImpactDialog.css';
import {
	IMPACT_FORM_FIELDS,
	getVisibleImpactFields,
} from '../../video-viewer/components/community-impact/impactFormFields';
import { formatDate } from '../formatDate';
import { CategoryIcon } from './CategoryEmblem';
import { LegacyEntryForm } from './LegacyEntryForm';
import {
	ACTIONS_BY_STATUS,
	APPROVE_ACTION_CLASSES,
	CONFIRM_ACTION_CLASSES,
	DANGER_ACTION_CLASSES,
	DELETE_TRIGGER_CLASSES,
	ReviewConfirmDialog,
} from './reviewActions';

export const STATUS_TONES = { waiting_approval: 'warning', approved: 'success', rejected: 'danger' };

// A film saved with no title still gets a name, so its link can be read and followed.
export function filmTitle(media) {
	return media.title || 'Untitled video';
}

// What each form action sends, says once it is saved, and asks before it is sent.
const INTENTS = {
	save: {
		status: null,
		notice: { tone: 'info', message: 'Changes saved.' },
		question: { title: 'Save changes?', message: 'Your edits replace what the entry says now.' },
		confirmLabel: 'SAVE CHANGES',
		confirmClassName: CONFIRM_ACTION_CLASSES,
	},
	reject: {
		status: 'rejected',
		notice: { tone: 'danger', message: 'Rejected. The submitter’s entry stays hidden.' },
		question: { title: 'Reject this entry?', message: 'It stays off the film page. Any edits you made are saved.' },
		confirmLabel: 'REJECT',
		confirmClassName: DANGER_ACTION_CLASSES,
	},
	approve: {
		status: 'approved',
		notice: { tone: 'success', message: 'Approved. It now shows on the film page.' },
		question: {
			title: 'Approve this entry?',
			message: 'It shows in the Community Impact section of the film page, with any edits you made.',
		},
		confirmLabel: 'APPROVE',
		confirmClassName: APPROVE_ACTION_CLASSES,
	},
};

const QUESTIONS = {
	delete: {
		title: 'Delete this entry?',
		message: 'It disappears from the film page too. This can’t be undone.',
		cancelLabel: 'CANCEL',
		confirmLabel: 'DELETE',
		confirmClassName: DANGER_ACTION_CLASSES,
	},
	discard: {
		title: 'Discard your changes?',
		message: 'Close without saving? Your changes to this entry will be lost.',
		cancelLabel: 'KEEP EDITING',
		confirmLabel: 'DISCARD CHANGES',
		confirmClassName: DANGER_ACTION_CLASSES,
	},
	...Object.fromEntries(
		Object.entries(INTENTS).map(([intent, { question, confirmLabel, confirmClassName }]) => [
			intent,
			{ ...question, cancelLabel: 'CANCEL', confirmLabel, confirmClassName },
		])
	),
};

const NOTICE_TONES = {
	success: 'bg-bg-success-subtle text-text-success',
	danger: 'bg-bg-danger-subtle text-text-danger',
	info: 'bg-bg-label text-text-on-label',
};

const COPY_FEEDBACK_MS = 1600;

// Only a web link is shown as a link, so a stored link cannot run script.
function safeLink(text) {
	try {
		const url = new URL((text ?? '').trim());
		return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
	} catch {
		return '';
	}
}

// The impact form can save an entry only when every field it requires is filled in.
function hasRequiredFields(entry) {
	return getVisibleImpactFields(entry.category, entry)
		.filter((field) => field.required)
		.every((field) => String(entry[field.name] ?? '').trim() !== '');
}

function firstMessage(value) {
	if (Array.isArray(value)) return value.length ? firstMessage(value[0]) : '';
	if (value && typeof value === 'object') {
		const key = Object.keys(value)[0];
		return key ? firstMessage(value[key]) : '';
	}
	return typeof value === 'string' ? value : '';
}

// The first field error of a rejected save, in the shape the forms show next to a field.
function toSubmitError(fieldErrors) {
	if (!fieldErrors || typeof fieldErrors !== 'object') return null;
	const field = Object.keys(fieldErrors).find((key) => key !== 'detail' && key !== 'non_field_errors');
	const message = firstMessage(field ? fieldErrors[field] : fieldErrors);
	return message ? { field: field ?? null, message } : null;
}

function ReviewEntry({ entry, config, onClose, onSave, onDelete }) {
	const [notice, setNotice] = useState(null);
	const [submitError, setSubmitError] = useState(null);
	const [pending, setPending] = useState(false);
	const [question, setQuestion] = useState(null);
	const [dirty, setDirty] = useState(false);
	const [copyStatus, setCopyStatus] = useState('');
	// What the form starts from; a new version starts it again from what the server stored.
	const [formBase, setFormBase] = useState({ entry, version: 0 });
	const edits = useRef(0);
	const returnFocus = useRef(null);
	const headingRef = useRef(null);
	const linkRef = useRef(null);
	const copyTimer = useRef(null);

	useEffect(() => () => window.clearTimeout(copyTimer.current), []);
	const statusLabels = Object.fromEntries(config.statuses.map((status) => [status.value, status.label]));
	const categoryLabel =
		config.categories.find((category) => category.value === entry.category)?.label ?? entry.category_label;
	const actions = ACTIONS_BY_STATUS[entry.status] ?? ACTIONS_BY_STATUS.waiting_approval;
	const linkHref = safeLink(entry.url);
	// The impact form edits the categories it offers. An older category keeps its own fields,
	// and so does an entry missing a field the form requires, such as one added before the
	// form or given only a year in Django admin, so a title fix doesn't make the manager
	// invent the rest. The choice follows the entry the form starts from, so a list reload or
	// a save's answer doesn't swap the form under a draft.
	const categoryOffered = Boolean(IMPACT_FORM_FIELDS[entry.category]);
	const usesImpactForm = categoryOffered && hasRequiredFields(formBase.entry);
	const legacyNote = categoryOffered
		? 'This entry is missing details the current form requires, so it keeps the fields it has.'
		: `${categoryLabel} is no longer offered for new entries, so the category can’t be changed.`;

	function noteEdit() {
		edits.current += 1;
		setDirty(true);
		setNotice(null);
	}

	function ask(kind, payload = null) {
		returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		setQuestion({ kind, payload });
	}

	// Focus goes back to the control that asked, or to the heading when that control is gone.
	// Focus already on a control in the drawer stays there: a field the manager went back to
	// while the save was on its way, or one the form marked invalid.
	function restoreFocus() {
		const drawer = headingRef.current?.closest('[role="dialog"]');
		const active = document.activeElement;
		if (drawer && active !== drawer && drawer.contains(active)) return;
		const target = returnFocus.current;
		(target?.isConnected && !target.disabled ? target : headingRef.current)?.focus();
	}

	// Escape, the overlay and the close button ask before dropping unsaved changes, and wait
	// while a save or delete is on its way. An open question takes Escape itself.
	function requestClose() {
		if (pending) return;
		if (dirty) ask('discard');
		else onClose();
	}

	// The question's dialog gives focus back to the control that asked it.
	function dismissQuestion() {
		if (!pending) setQuestion(null);
	}

	async function deleteEntry() {
		setPending(true);
		try {
			await onDelete(entry);
		} catch {
			setQuestion(null);
			setPending(false);
			setNotice({ tone: 'danger', message: 'The entry wasn’t deleted. Try again.' });
		}
	}

	async function submit(intent, payload) {
		const { status, notice: savedNotice } = INTENTS[intent];
		const editsAtSubmit = edits.current;
		setQuestion(null);
		setPending(true);
		setSubmitError(null);
		setNotice(null);
		try {
			const saved = await onSave(entry, status ? { ...payload, status } : payload);
			// An edit typed while the save was on its way stays unsaved, and stays on screen.
			if (edits.current === editsAtSubmit) {
				setDirty(false);
				// The form goes on from what the server stored. A value stored differently, such as
				// a title without markup, starts the form again to show it, and a field the entry
				// now has can move it to the impact form.
				const storedDifferently = Object.keys(payload).some(
					(field) => String(saved[field] ?? '') !== String(payload[field] ?? '')
				);
				setFormBase(({ version }) => ({ entry: saved, version: storedDifferently ? version + 1 : version }));
			}
			setNotice(savedNotice);
		} catch (error) {
			const fieldError = toSubmitError(error.fieldErrors);
			setSubmitError(fieldError);
			setNotice({
				tone: 'danger',
				message: fieldError
					? 'Fix the field marked below, then try again.'
					: 'The entry wasn’t saved. Try again.',
			});
		} finally {
			setPending(false);
			// The buttons are enabled again only once the save has settled.
			window.setTimeout(restoreFocus, 0);
		}
	}

	function answerYes() {
		if (question.kind === 'discard') onClose();
		else if (question.kind === 'delete') deleteEntry();
		else submit(question.kind, question.payload);
	}

	function showCopyStatus(message) {
		window.clearTimeout(copyTimer.current);
		setCopyStatus(message);
		copyTimer.current = window.setTimeout(() => setCopyStatus(''), COPY_FEEDBACK_MS);
	}

	// A copy that settles after the drawer has closed does nothing.
	function copyLink() {
		const link = linkRef.current;
		const selectLink = () => {
			if (!link.isConnected) return;
			const range = document.createRange();
			range.selectNodeContents(link);
			window.getSelection()?.removeAllRanges();
			window.getSelection()?.addRange(range);
			showCopyStatus('Couldn’t copy. The link is selected, so press Ctrl+C or ⌘C.');
		};
		if (!navigator.clipboard) {
			selectLink();
			return;
		}
		navigator.clipboard.writeText(linkHref).then(() => {
			if (link.isConnected) showCopyStatus('Link copied');
		}, selectLink);
	}

	const formProps = {
		actions,
		onSubmit: (payload, intent) => ask(intent, payload),
		onSubmitErrorClear: () => setSubmitError(null),
		onValuesChange: noteEdit,
		submitError,
		submitting: pending,
	};
	const openQuestion = question ? QUESTIONS[question.kind] : null;

	return (
		<ManageDrawer open label="Review entry" onRequestClose={requestClose}>
			<div className="flex items-start justify-between gap-3 px-[26px] pt-[26px] pb-4 max-sm:px-5 max-sm:pt-5">
				<div className="flex min-w-0 flex-col items-start gap-2">
					<p className="body-body-16-regular m-0 text-text-muted">Review entry</p>
					<div className="flex items-center gap-3">
						<CategoryIcon category={entry.category} />
						<h2
							ref={headingRef}
							tabIndex={-1}
							className="heading-h5-24-medium m-0 text-text-strong focus:outline-none"
						>
							{categoryLabel}
						</h2>
					</div>
					<StatusPill tone={STATUS_TONES[entry.status]}>{statusLabels[entry.status]}</StatusPill>
				</div>
				<button
					type="button"
					aria-label="Close review panel"
					className="inline-flex size-9 cursor-pointer items-center justify-center rounded-ds-4 border-0 bg-transparent text-text-subtle hover:bg-bg-surface-muted hover:text-text-strong max-sm:size-11"
					onClick={requestClose}
				>
					<Icon name="close" size={18} decorative />
				</button>
			</div>

			<div role="status">
				{notice ? (
					<p className={cn('body-body-14-medium m-0 px-[26px] py-3 max-sm:px-5', NOTICE_TONES[notice.tone])}>
						{notice.message}
					</p>
				) : null}
			</div>

			<dl className="body-body-12-regular m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 border-b border-border-subtle px-[26px] py-4 max-sm:px-5">
				<dt className="text-text-muted">Film</dt>
				<dd className="m-0">
					<a href={entry.media.url} className="body-body-12-medium text-text-link hover:text-text-link-hover">
						{filmTitle(entry.media)}
					</a>
				</dd>
				<dt className="text-text-muted">Submitted by</dt>
				<dd className="m-0 text-text">{entry.user.username}</dd>
				<dt className="text-text-muted">Added</dt>
				<dd className="m-0 text-text">{formatDate(entry.add_date)}</dd>
				<dt className="text-text-muted">Last edited</dt>
				<dd className={cn('m-0', entry.edited_by ? 'text-text' : 'text-text-muted')}>
					{entry.edited_by
						? `${entry.edited_by.username} · ${formatDate(entry.edit_date)}`
						: 'Not edited yet'}
				</dd>
				{linkHref ? (
					<>
						<dt className="text-text-muted">Link</dt>
						<dd className="m-0 flex min-w-0 items-center gap-2">
							<a
								ref={linkRef}
								href={linkHref}
								target="_blank"
								rel="noopener noreferrer"
								className="body-body-12-medium min-w-0 truncate text-text-link hover:text-text-link-hover"
							>
								{linkHref}
							</a>
							<button
								type="button"
								aria-label="Copy link"
								title="Copy link"
								onClick={copyLink}
								className={cn(
									'inline-flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-ds-4 border bg-bg-surface-raised hover:border-border-strong hover:text-text-strong max-sm:size-11',
									copyStatus === 'Link copied'
										? 'border-border-success text-text-success'
										: 'border-border text-text-muted'
								)}
							>
								<Icon name={copyStatus === 'Link copied' ? 'check' : 'copy'} size={14} decorative />
							</button>
							<span role="status" className="sr-only">
								{copyStatus}
							</span>
						</dd>
					</>
				) : null}
			</dl>

			<div className="px-[26px] py-6 max-sm:px-5">
				{usesImpactForm ? (
					<ImpactForm key={formBase.version} intro={false} impact={formBase.entry} {...formProps} />
				) : (
					<LegacyEntryForm
						key={formBase.version}
						entry={formBase.entry}
						note={legacyNote}
						limits={config.limits}
						{...formProps}
					/>
				)}
				{/* DELETE sits on its own row under the form's actions, away from them. */}
				<div className="mt-4 flex border-t border-border-subtle pt-4">
					<Button
						variant="text"
						className={DELETE_TRIGGER_CLASSES}
						disabled={pending}
						onClick={() => ask('delete')}
					>
						DELETE
					</Button>
				</div>
				{openQuestion ? (
					<ReviewConfirmDialog
						{...openQuestion}
						disabled={pending}
						onCancel={dismissQuestion}
						onConfirm={answerYes}
					/>
				) : null}
			</div>
		</ManageDrawer>
	);
}

/** Opens an entry for review; a different entry starts a fresh form. */
export function ReviewDrawer({ entry, config, onClose, onSave, onDelete }) {
	return entry ? (
		<ReviewEntry
			key={entry.uid}
			entry={entry}
			config={config}
			onClose={onClose}
			onSave={onSave}
			onDelete={onDelete}
		/>
	) : null;
}
