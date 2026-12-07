import { useEffect, useRef, useState } from 'react';
import { Icon } from '../../shared/components';
import { MANAGE_FIELD_CLASS, MANAGE_SELECT_CLASS, ManageButton, ManageDrawer, StatusPill } from '../../manage';
import { cn } from '../../shared/utils/classNames';
import { formatDate } from '../formatDate';

export const STATUS_TONES = { waiting_approval: 'warning', approved: 'success', rejected: 'danger' };
const FIELDS = ['category', 'title', 'event_date', 'url', 'details'];

function countWords(text) {
	const trimmed = text.trim();
	return trimmed ? trimmed.split(/\s+/).length : 0;
}

// Only a web link gets the Open button, so a stored link cannot run script.
function safeLink(text) {
	try {
		const url = new URL(text.trim());
		return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
	} catch {
		return '';
	}
}

function draftOf(entry) {
	return Object.fromEntries(FIELDS.map((field) => [field, entry[field] ?? '']));
}

// The label sits in its own row, with the field's counter, because legacy global CSS
// adds a bottom margin to a control that directly follows a label.
function FieldLabel({ htmlFor, required = false, aside = null, children }) {
	return (
		<div className="mb-1 flex justify-between gap-3">
			<label htmlFor={htmlFor} className="body-body-12-medium block text-text-muted">
				{children}
				{required ? (
					<span aria-hidden="true" className="text-text-required">
						{' '}
						*
					</span>
				) : null}
			</label>
			{aside}
		</div>
	);
}

const NOTICE_TONES = {
	success: 'bg-bg-success-subtle text-text-success',
	danger: 'bg-bg-danger-subtle text-text-danger',
	info: 'bg-bg-label text-text-on-label',
};

function FieldError({ id, messages }) {
	if (!messages?.length) return null;
	return (
		<p id={id} className="body-body-12-regular m-0 mt-1 text-text-danger">
			{messages.join(' ')}
		</p>
	);
}

function errorProps(id, messages) {
	return messages?.length ? { 'aria-invalid': 'true', 'aria-describedby': id } : {};
}

const COPY_FEEDBACK_MS = 1600;
const DANGER_BUTTON = 'border-border-danger text-text-danger hover:bg-bg-danger-subtle hover:text-text-danger';
const focusOnMount = (element) => element?.focus();

/** A question inside the drawer, so the drawer stays the only dialog. */
function InlineConfirm({ label, message, cancelLabel, confirmLabel, onCancel, onConfirm, disabled }) {
	return (
		<div
			role="alertdialog"
			aria-label={label}
			className="mx-[26px] mb-4 flex flex-col gap-2 rounded-lg bg-bg-danger-subtle p-3 text-text-danger max-sm:mx-5"
		>
			<p className="body-body-14-medium m-0">{message}</p>
			<div className="flex flex-wrap justify-end gap-2">
				<ManageButton ref={focusOnMount} variant="text" size="sm" onClick={onCancel}>
					{cancelLabel}
				</ManageButton>
				<ManageButton
					variant="secondary-outline"
					size="sm"
					className={DANGER_BUTTON}
					disabled={disabled}
					onClick={onConfirm}
				>
					{confirmLabel}
				</ManageButton>
			</div>
		</div>
	);
}

function ReviewEntry({ entry, config, onClose, onSave, onDelete }) {
	const [draft, setDraft] = useState(() => draftOf(entry));
	const [notice, setNotice] = useState(null);
	const [fieldErrors, setFieldErrors] = useState({});
	const [pending, setPending] = useState(false);
	const [confirming, setConfirming] = useState(null);
	const [copyStatus, setCopyStatus] = useState('');
	const deleteButtonRef = useRef(null);
	const urlFieldRef = useRef(null);
	const copyTimer = useRef(null);

	useEffect(() => () => window.clearTimeout(copyTimer.current), []);
	const categories = Object.fromEntries(config.categories.map((category) => [category.value, category]));
	const statusLabels = Object.fromEntries(config.statuses.map((status) => [status.value, status.label]));
	const category = categories[draft.category] ?? config.categories[0];
	const words = countWords(draft.details);
	const linkHref = safeLink(draft.url);
	const { titleMaxLength, detailsMaxWords } = config.limits;
	const changedFields = FIELDS.filter((field) => draft[field] !== (entry[field] ?? ''));
	const isDirty = changedFields.length > 0;
	const isInvalid = !draft.title.trim() || !draft.event_date || words > detailsMaxWords;

	// Escape, the overlay and the close button ask first when there are unsaved changes,
	// and wait while a save or delete is on its way.
	function requestClose() {
		if (pending) return;
		if (confirming === 'discard') setConfirming(null);
		else if (isDirty) setConfirming('discard');
		else onClose();
	}

	function cancelDelete() {
		setConfirming(null);
		deleteButtonRef.current?.focus();
	}

	async function confirmDelete() {
		setPending(true);
		try {
			await onDelete(entry);
		} catch {
			setConfirming(null);
			setPending(false);
			setNotice({ tone: 'danger', message: 'The entry wasn’t deleted. Try again.' });
		}
	}

	function showCopyStatus(message) {
		window.clearTimeout(copyTimer.current);
		setCopyStatus(message);
		copyTimer.current = window.setTimeout(() => setCopyStatus(''), COPY_FEEDBACK_MS);
	}

	function copyLink() {
		const selectField = () => {
			urlFieldRef.current?.focus();
			urlFieldRef.current?.select();
			showCopyStatus('Couldn’t copy. The link is selected, so press Ctrl+C or ⌘C.');
		};
		if (!navigator.clipboard) {
			selectField();
			return;
		}
		navigator.clipboard.writeText(linkHref).then(() => showCopyStatus('Link copied'), selectField);
	}

	function edit(field) {
		return (event) => {
			const { value } = event.target;
			setDraft((current) => ({ ...current, [field]: value }));
			setNotice(null);
		};
	}

	async function submit(status, successNotice) {
		const submitted = draft;
		const changes = Object.fromEntries(changedFields.map((field) => [field, submitted[field]]));
		if (status) changes.status = status;
		setPending(true);
		setFieldErrors({});
		setNotice(null);
		try {
			const saved = await onSave(entry, changes);
			// A field edited again while the save was on its way keeps the newer text, still unsaved.
			const savedDraft = draftOf(saved);
			setDraft((current) =>
				Object.fromEntries(
					FIELDS.map((field) => [
						field,
						current[field] === submitted[field] ? savedDraft[field] : current[field],
					])
				)
			);
			setNotice(successNotice);
		} catch (error) {
			const errors = error.fieldErrors ?? {};
			const otherErrors = Object.entries(errors)
				.filter(([field]) => !FIELDS.includes(field))
				.flatMap(([, messages]) => messages);
			setFieldErrors(errors);
			setNotice({
				tone: 'danger',
				message: otherErrors.length
					? otherErrors.join(' ')
					: error.fieldErrors
						? 'Fix the fields marked below, then save again.'
						: 'The entry wasn’t saved. Try again.',
			});
		} finally {
			setPending(false);
		}
	}

	const errorId = (field) => `film-impact-edit-${field}-error`;

	return (
		<ManageDrawer open label="Review entry" onRequestClose={requestClose}>
			<div className="flex items-start justify-between gap-3 px-[26px] pt-[26px] pb-4 max-sm:px-5 max-sm:pt-5">
				<div className="flex min-w-0 flex-col items-start gap-2">
					<p className="body-body-16-regular m-0 text-text-muted">Review entry</p>
					<h2 className="heading-h5-24-medium m-0 text-text-strong">{category.label}</h2>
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
						{entry.media.title}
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
			</dl>

			<div className="flex flex-col gap-4 px-[26px] py-4 max-sm:px-5">
				<div>
					<FieldLabel htmlFor="film-impact-edit-category">Category</FieldLabel>
					{category.writable ? (
						<select
							id="film-impact-edit-category"
							className={MANAGE_SELECT_CLASS}
							value={draft.category}
							onChange={edit('category')}
							{...errorProps(errorId('category'), fieldErrors.category)}
						>
							{config.categories
								.filter((option) => option.writable)
								.map((option) => (
									<option key={option.value} value={option.value}>
										{option.label}
									</option>
								))}
						</select>
					) : (
						<>
							<input
								id="film-impact-edit-category"
								type="text"
								className={MANAGE_FIELD_CLASS}
								value={category.label}
								disabled
							/>
							<p className="body-body-12-regular m-0 mt-1 text-text-muted">
								The site counts this category on its own, so it can’t be changed here.
							</p>
						</>
					)}
					<FieldError id={errorId('category')} messages={fieldErrors.category} />
				</div>
				<div>
					<FieldLabel
						htmlFor="film-impact-edit-title"
						required
						aside={
							<span
								className={cn(
									'body-body-12-regular',
									draft.title.length === 0 ? 'text-text-danger' : 'text-text-muted'
								)}
							>
								{draft.title.length} / {titleMaxLength}
							</span>
						}
					>
						Title
					</FieldLabel>
					<input
						id="film-impact-edit-title"
						type="text"
						className={MANAGE_FIELD_CLASS}
						maxLength={titleMaxLength}
						required
						value={draft.title}
						onChange={edit('title')}
						{...errorProps(errorId('title'), fieldErrors.title)}
					/>
					<FieldError id={errorId('title')} messages={fieldErrors.title} />
				</div>
				<div>
					<FieldLabel htmlFor="film-impact-edit-date" required>
						Event date
					</FieldLabel>
					<input
						id="film-impact-edit-date"
						type="date"
						className={MANAGE_FIELD_CLASS}
						required
						value={draft.event_date}
						onChange={edit('event_date')}
						{...errorProps(errorId('event_date'), fieldErrors.event_date)}
					/>
					<FieldError id={errorId('event_date')} messages={fieldErrors.event_date} />
				</div>
				<div>
					<FieldLabel htmlFor="film-impact-edit-url">Link</FieldLabel>
					<div className="flex gap-2">
						<input
							id="film-impact-edit-url"
							type="url"
							className={cn(MANAGE_FIELD_CLASS, 'min-w-0 flex-1')}
							placeholder="https://"
							ref={urlFieldRef}
							value={draft.url}
							onChange={edit('url')}
							{...errorProps(errorId('url'), fieldErrors.url)}
						/>
						{linkHref ? (
							<a
								href={linkHref}
								target="_blank"
								rel="noopener noreferrer"
								aria-label="Open link in a new tab"
								title="Open link"
								className="inline-flex size-10 shrink-0 items-center justify-center rounded-ds-4 border border-border bg-bg-surface-raised text-text-muted hover:border-border-strong hover:text-text-strong"
							>
								<Icon name="openInNew" size={18} decorative />
							</a>
						) : null}
						{linkHref ? (
							<button
								type="button"
								aria-label="Copy link"
								title="Copy link"
								onClick={copyLink}
								className={cn(
									'inline-flex size-10 shrink-0 cursor-pointer items-center justify-center rounded-ds-4 border bg-bg-surface-raised hover:border-border-strong hover:text-text-strong',
									copyStatus === 'Link copied'
										? 'border-border-success text-text-success'
										: 'border-border text-text-muted'
								)}
							>
								<Icon name={copyStatus === 'Link copied' ? 'check' : 'copy'} size={18} decorative />
							</button>
						) : null}
					</div>
					<span role="status" className="sr-only">
						{copyStatus}
					</span>
					<FieldError id={errorId('url')} messages={fieldErrors.url} />
				</div>
				<div>
					<FieldLabel
						htmlFor="film-impact-edit-details"
						aside={
							<span
								className={cn(
									'body-body-12-regular',
									words > detailsMaxWords ? 'text-text-danger' : 'text-text-muted'
								)}
							>
								{words} / {detailsMaxWords} words
							</span>
						}
					>
						Details
					</FieldLabel>
					<textarea
						id="film-impact-edit-details"
						className={cn(MANAGE_FIELD_CLASS, 'h-auto min-h-28 resize-y py-2')}
						value={draft.details}
						onChange={edit('details')}
						{...errorProps(errorId('details'), fieldErrors.details)}
					/>
					<FieldError id={errorId('details')} messages={fieldErrors.details} />
				</div>
			</div>

			{confirming === 'delete' ? (
				<InlineConfirm
					label="Confirm delete"
					message="Delete this entry? It disappears from the film page too."
					cancelLabel="Cancel"
					confirmLabel="Delete entry"
					disabled={pending}
					onCancel={cancelDelete}
					onConfirm={confirmDelete}
				/>
			) : null}
			{confirming === 'discard' ? (
				<InlineConfirm
					label="Discard changes"
					message="Close without saving? Your changes to this entry will be lost."
					cancelLabel="Keep editing"
					confirmLabel="Discard changes"
					disabled={pending}
					onCancel={() => setConfirming(null)}
					onConfirm={onClose}
				/>
			) : null}

			<div className="mt-auto flex flex-wrap gap-3 px-[26px] pt-4 pb-[26px] max-sm:px-5 max-sm:pb-5">
				<ManageButton
					ref={deleteButtonRef}
					variant="secondary-outline"
					size="sm"
					className={DANGER_BUTTON}
					disabled={pending}
					onClick={() => setConfirming('delete')}
				>
					Delete
				</ManageButton>
				<span className="flex-1" />
				<ManageButton
					variant="secondary-outline"
					size="sm"
					disabled={!isDirty || isInvalid || pending}
					onClick={() => submit(null, { tone: 'info', message: 'Changes saved.' })}
				>
					Save
				</ManageButton>
				<ManageButton
					variant="secondary-outline"
					size="sm"
					disabled={(entry.status === 'rejected' && !isDirty) || pending}
					onClick={() =>
						submit('rejected', { tone: 'danger', message: 'Rejected. The submitter’s entry stays hidden.' })
					}
				>
					Reject
				</ManageButton>
				<ManageButton
					variant="secondary"
					size="sm"
					disabled={isInvalid || (entry.status === 'approved' && !isDirty) || pending}
					onClick={() =>
						submit('approved', { tone: 'success', message: 'Approved. It now shows on the film page.' })
					}
				>
					Approve
				</ManageButton>
			</div>
		</ManageDrawer>
	);
}

/** Opens an entry for review; a different entry starts a fresh draft. */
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
