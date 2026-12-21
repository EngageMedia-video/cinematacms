import '../../static/css/tailwind.css';
import PropTypes from 'prop-types';
import { useEffect, useState } from 'react';
import { ManageToast } from '../manage/components/ManageToast';
import { Badge, Card, Icon, Text } from '../shared/components';
import { ImpactForm } from '../video-viewer/components/community-impact/AddImpactDialog';
import '../video-viewer/components/community-impact/AddImpactDialog.css';
import { getImpactIconConfig } from '../video-viewer/components/community-impact/impactIcons';
import { formatImpactDate } from '../video-viewer/components/community-impact/utils/formatDate';
import { filmImpactTabUrl, isReviewFromFilm } from '../video-viewer/components/community-impact/utils/reviewReturn';
import { navigateTo } from './navigateTo';

const STATUS_BADGES = {
	approved: { label: 'APPROVED', color: 'bg/status-approved' },
	waiting_approval: { label: 'WAITING FOR REVIEW', color: 'bg/status-waiting' },
	rejected: { label: 'REJECTED', color: 'bg/surface-inverse' },
};

const SAVE_ACTION = { intent: 'save', label: 'SAVE CHANGES', busyLabel: 'SAVING...' };
const APPROVE_ACTION = { intent: 'approve', label: 'APPROVE', busyLabel: 'APPROVING...' };
const FALLBACK_ERROR = 'The impact could not be saved. Please try again.';
const SAVED_MESSAGES = {
	approve: 'Impact approved. It now shows on the film page.',
	save: 'Changes saved.',
};
const RETURNING_MESSAGES = {
	approve: 'Impact approved. Returning to the film…',
	save: 'Changes saved. Returning to the film…',
};
// Long enough to read the message before the film page loads.
export const RETURN_TO_FILM_DELAY_MS = 2000;

export function getFilmImpactReviewConfig() {
	return (typeof window !== 'undefined' && window.MediaCMS?.filmImpactReviewPage) || {};
}

function firstMessage(value) {
	if (Array.isArray(value)) {
		return value.length ? firstMessage(value[0]) : '';
	}

	if (value && typeof value === 'object') {
		const key = Object.keys(value)[0];
		return key ? firstMessage(value[key]) : '';
	}

	return typeof value === 'string' ? value : '';
}

// The first field error from a DRF response, in the shape the impact form shows.
function toSubmitError(data) {
	if (!data || typeof data !== 'object') {
		return { field: null, message: FALLBACK_ERROR };
	}

	const field = Object.keys(data).find((key) => key !== 'detail' && key !== 'non_field_errors');
	if (field) {
		return { field, message: firstMessage(data[field]) || FALLBACK_ERROR };
	}

	return { field: null, message: firstMessage(data) || FALLBACK_ERROR };
}

async function requestImpact(url, { csrfToken, body, method = 'GET' } = {}) {
	const response = await fetch(url, {
		method,
		credentials: 'same-origin',
		headers: {
			Accept: 'application/json',
			...(body ? { 'Content-Type': 'application/json' } : {}),
			...(method !== 'GET' && csrfToken ? { 'X-CSRFToken': csrfToken } : {}),
		},
		body: body ? JSON.stringify(body) : undefined,
	});
	const data = await response.json().catch(() => null);

	return { ok: response.ok, status: response.status, data };
}

function DetailRow({ children, label }) {
	return (
		<div className="flex flex-col gap-1">
			<dt className="body-body-12-regular text-text-muted">{label}</dt>
			<dd className="body-body-14-regular m-0 text-text-strong [overflow-wrap:anywhere]">{children}</dd>
		</div>
	);
}

DetailRow.propTypes = {
	children: PropTypes.node,
	label: PropTypes.string.isRequired,
};

function ImpactSummary({ impact }) {
	const badge = STATUS_BADGES[impact.status];
	const icon = getImpactIconConfig(impact.category);
	const submitter = impact.user?.name || impact.user?.username;

	return (
		<Card className="flex flex-col gap-5 p-6">
			<div className="flex items-center gap-3">
				<span
					aria-hidden="true"
					className={`inline-flex size-8 shrink-0 items-center justify-center rounded-full ${icon.iconShellClassName}`}
				>
					<Icon name={icon.iconName} size={18} decorative />
				</span>
				<Text as="h2" variant="h6" className="m-0 text-text-strong">
					Impact details
				</Text>
			</div>
			<dl className="m-0 flex flex-col gap-4">
				<DetailRow label="Status">
					{badge ? (
						<Badge color={badge.color} className="caption-caption-10-semibold">
							{badge.label}
						</Badge>
					) : (
						impact.status_label
					)}
				</DetailRow>
				<DetailRow label="Kind of impact">{impact.category_label}</DetailRow>
				{impact.media ? (
					<DetailRow label="Film">
						<a
							href={impact.media.url}
							className="text-text-accent no-underline hover:underline focus-visible:ring-2 focus-visible:ring-ring-focus"
						>
							{impact.media.title}
						</a>
					</DetailRow>
				) : null}
				{submitter ? <DetailRow label="Added by">{submitter}</DetailRow> : null}
				{impact.add_date ? <DetailRow label="Submitted">{formatImpactDate(impact.add_date)}</DetailRow> : null}
			</dl>
		</Card>
	);
}

ImpactSummary.propTypes = {
	impact: PropTypes.object.isRequired,
};

export function FilmImpactReviewPage({ config = getFilmImpactReviewConfig() }) {
	const [impact, setImpact] = useState(null);
	const [loadState, setLoadState] = useState('loading');
	const [submitting, setSubmitting] = useState(false);
	const [submitError, setSubmitError] = useState(null);
	const [toast, setToast] = useState('');
	// A reviewer who came from the film's REVIEW button goes back to the film after a save.
	const [fromFilm] = useState(() => isReviewFromFilm(window.location.search));
	const [returnUrl, setReturnUrl] = useState('');

	useEffect(() => {
		let active = true;

		requestImpact(config.apiUrl)
			.then(({ ok, data }) => {
				if (!active) {
					return;
				}
				if (ok && data) {
					setImpact(data);
					setLoadState('ready');
				} else {
					setLoadState('error');
				}
			})
			.catch(() => active && setLoadState('error'));

		return () => {
			active = false;
		};
	}, [config.apiUrl]);

	useEffect(() => {
		if (!returnUrl) {
			return undefined;
		}

		const timer = window.setTimeout(() => navigateTo(returnUrl), RETURN_TO_FILM_DELAY_MS);
		return () => window.clearTimeout(timer);
	}, [returnUrl]);

	async function handleSubmit(payload, intent) {
		setSubmitting(true);
		setSubmitError(null);
		setToast('');

		try {
			const body = intent === 'approve' ? { ...payload, status: 'approved' } : payload;
			const { ok, data } = await requestImpact(config.apiUrl, {
				method: 'PATCH',
				body,
				csrfToken: config.csrfToken,
			});

			if (ok && data) {
				setImpact(data);
				const filmUrl = fromFilm && data.media?.url ? filmImpactTabUrl(data.media.url) : '';
				setToast(filmUrl ? RETURNING_MESSAGES[intent] : SAVED_MESSAGES[intent]);
				setReturnUrl(filmUrl);
			} else {
				setSubmitError(toSubmitError(data));
			}
		} catch {
			setSubmitError({ field: null, message: FALLBACK_ERROR });
		} finally {
			setSubmitting(false);
		}
	}

	return (
		<main className="@container/page mx-4 py-8 text-text sm:mx-6 lg:mx-10">
			<div className="grid grid-cols-1 gap-8 @5xl/page:grid-cols-[minmax(0,1fr)_340px] @5xl/page:items-start">
				<header className="flex flex-col gap-4 @5xl/page:col-span-2">
					<div className="flex items-center">
						<Text variant="h4" as="h1" className="m-0 flex-1 text-text-strong">
							Review Community Impact
						</Text>
						<span className="body-body-12-regular shrink-0 text-text-required">* Required</span>
					</div>
					<Text variant="body-16" color="description" className="m-0 max-w-180">
						Check the details, correct anything that needs it, and approve the impact to show it on the film
						page.
					</Text>
				</header>

				{loadState === 'loading' ? (
					<p className="body-body-14-regular m-0 text-text-muted">Loading the impact…</p>
				) : null}

				{loadState === 'error' ? (
					<p role="alert" className="body-body-14-regular m-0 text-text-danger">
						This impact could not be loaded. It may have been deleted.{' '}
						{config.manageUrl ? (
							<a href={config.manageUrl} className="text-text-accent">
								Back to Manage Film Impact
							</a>
						) : null}
					</p>
				) : null}

				{loadState === 'ready' && impact ? (
					<>
						<Card className="p-6">
							<ImpactForm
								key={impact.uid}
								intro={false}
								impact={impact}
								actions={impact.status === 'approved' ? [SAVE_ACTION] : [SAVE_ACTION, APPROVE_ACTION]}
								onCancel={() => {
									window.location.href = impact.media?.url || config.manageUrl || '/';
								}}
								onSubmit={handleSubmit}
								onSubmitErrorClear={() => setSubmitError(null)}
								submitError={submitError}
								// The form stays locked while the page returns to the film.
								submitting={submitting || Boolean(returnUrl)}
							/>
						</Card>
						<ImpactSummary impact={impact} />
					</>
				) : null}
			</div>

			{toast ? <ManageToast message={toast} onDismiss={() => setToast('')} /> : null}
		</main>
	);
}

FilmImpactReviewPage.propTypes = {
	config: PropTypes.shape({
		apiUrl: PropTypes.string,
		csrfToken: PropTypes.string,
		impactUid: PropTypes.string,
		manageUrl: PropTypes.string,
	}),
};
