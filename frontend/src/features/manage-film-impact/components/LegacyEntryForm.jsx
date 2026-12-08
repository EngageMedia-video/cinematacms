import { useRef, useState } from 'react';
import { EditorField, TextField } from '../../shared/components';
import { normalizeImpactLink } from '../../video-viewer/components/community-impact/AddImpactDialog';
import { FormActions } from './reviewActions';

const FIELDS = ['title', 'event_date', 'url', 'details'];
const REQUIRED_MESSAGE = 'This field is required.';
const INVALID_LINK_MESSAGE = 'Enter a valid https link, e.g. https://drive.google.com/file/d/abc/view';

function valuesOf(entry) {
	return Object.fromEntries(FIELDS.map((field) => [field, entry[field] ?? '']));
}

/**
 * The fields of an entry the impact form can't edit: one in a category the form no longer
 * offers (featured, saves, academic, curated), or one added before the form, with an event
 * date and none of the newer fields. Like the impact form, it checks the fields on submit
 * and hands the page a payload and an intent. An entry with a year can go without an exact
 * day; one without a year needs it, as the API does.
 */
export function LegacyEntryForm({
	entry,
	note,
	limits,
	actions,
	onSubmit,
	onSubmitErrorClear,
	onValuesChange,
	submitError,
	submitting,
}) {
	const [values, setValues] = useState(() => valuesOf(entry));
	const [errors, setErrors] = useState({});
	const [pendingIntent, setPendingIntent] = useState(actions[actions.length - 1].intent);
	const formRef = useRef(null);
	const serverFieldError = submitError?.field && FIELDS.includes(submitError.field) ? submitError : null;
	const formError = submitError && !serverFieldError ? submitError.message : '';
	const dateRequired = entry.year == null;

	function errorFor(field) {
		return errors[field] || (serverFieldError?.field === field ? serverFieldError.message : '');
	}

	function change(field) {
		return (event) => {
			const next = { ...values, [field]: event.target.value };
			setValues(next);
			setErrors(({ [field]: _removed, ...rest }) => rest);
			if (submitError) onSubmitErrorClear?.();
			onValuesChange?.(next);
		};
	}

	function submit(event, intent = actions[actions.length - 1].intent) {
		event.preventDefault();
		if (submitting) return;
		setPendingIntent(intent);
		const title = values.title.trim();
		const url = normalizeImpactLink(values.url);
		const nextErrors = {};
		if (!title) nextErrors.title = REQUIRED_MESSAGE;
		if (dateRequired && !values.event_date) nextErrors.event_date = REQUIRED_MESSAGE;
		if (url === null) nextErrors.url = INVALID_LINK_MESSAGE;
		setErrors(nextErrors);
		const firstInvalid = FIELDS.find((field) => nextErrors[field]);
		if (firstInvalid) {
			formRef.current?.querySelector(`[name="${firstInvalid}"]`)?.focus();
			return;
		}
		onSubmit({ title, event_date: values.event_date || null, url, details: values.details.trim() }, intent);
	}

	return (
		<form ref={formRef} noValidate onSubmit={(event) => submit(event)} className="flex flex-col gap-6">
			<p className="body-body-14-regular m-0 text-text-muted">{note}</p>
			<div className="flex flex-col gap-4">
				<TextField
					className="impact-add-field w-full"
					label="Title"
					name="title"
					maxLength={limits.titleMaxLength}
					required
					value={values.title}
					onChange={change('title')}
					helperText={errorFor('title')}
					invalid={Boolean(errorFor('title'))}
				/>
				<TextField
					className="impact-add-field w-full"
					label="Event date"
					name="event_date"
					type="date"
					required={dateRequired}
					value={values.event_date}
					onChange={change('event_date')}
					helperText={errorFor('event_date')}
					invalid={Boolean(errorFor('event_date'))}
				/>
				<EditorField
					className="impact-add-field impact-details-field w-full"
					label="Details"
					name="details"
					value={values.details}
					onChange={change('details')}
					helperText={errorFor('details')}
					invalid={Boolean(errorFor('details'))}
					maxWordsLength={limits.detailsMaxWords}
				/>
				<TextField
					className="impact-add-field w-full"
					label="Link"
					name="url"
					type="url"
					placeholder="https://..."
					value={values.url}
					onChange={change('url')}
					helperText={errorFor('url')}
					invalid={Boolean(errorFor('url'))}
				/>
			</div>
			{formError ? (
				<p className="body-body-14-regular m-0 text-center text-text-danger" role="alert">
					{formError}
				</p>
			) : null}
			<FormActions actions={actions} pendingIntent={pendingIntent} submitting={submitting} onAction={submit} />
		</form>
	);
}
