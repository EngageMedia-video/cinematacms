import { QueryClientProvider } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Icon } from '../shared/components';
import {
	ManageButton,
	ManagePageHeader,
	ManagePagination,
	ManageResultsState,
	ManageStatusTabs,
	ManageTable,
	ManageToast,
	StatusPill,
} from '../manage';
import { CategoryEmblem } from './components/CategoryEmblem';
import { FilmImpactFilters } from './components/FilmImpactFilters';
import { ReviewDrawer, STATUS_TONES, filmTitle } from './components/ReviewDrawer';
import {
	APPROVE_ACTION_CLASSES,
	APPROVE_FILL,
	DANGER_ACTION_CLASSES,
	DANGER_FILL,
	ReviewConfirmDialog,
} from './components/reviewActions';
import { DEFAULT_FILTERS, readFilters, filtersToSearch } from './filters';
import { formatDate } from './formatDate';
import { listKeyFor, useDeleteEntry, useEntries, useEntry, useSaveEntry, useSavingUids } from './hooks';
import { readManageFilmImpactConfig } from './pageConfig';
import { createFilmImpactQueryClient } from './queryClient';

const RESULTS_ID = 'film-impact-results';
const STATUS_VERBS = { approved: ['Approved', 'approve'], rejected: ['Rejected', 'reject'] };
// What a row asks before it approves or rejects an entry, as the drawer does.
const ROW_QUESTIONS = {
	approved: {
		title: 'Approve this entry?',
		message: (title) => `“${title}” shows in the Community Impact section of the film page.`,
		confirmLabel: 'APPROVE',
		confirmClassName: APPROVE_ACTION_CLASSES,
	},
	rejected: {
		title: 'Reject this entry?',
		message: (title) => `“${title}” stays off the film page.`,
		confirmLabel: 'REJECT',
		confirmClassName: DANGER_ACTION_CLASSES,
	},
};
// Approve and reject in a row are filled green and red, as in the review drawer.
const ROW_ICON_BUTTON =
	'inline-flex size-9 cursor-pointer items-center justify-center rounded-ds-4 border transition-colors focus-visible:ring-2 focus-visible:ring-ring-focus max-sm:size-11';

function RowStatusButton({ label, icon, toneClassName, onClick, disabled }) {
	return (
		<button
			type="button"
			aria-label={label}
			disabled={disabled}
			className={`${ROW_ICON_BUTTON} ${toneClassName} disabled:cursor-not-allowed disabled:opacity-45`}
			onClick={onClick}
		>
			<Icon name={icon} size={18} decorative />
		</button>
	);
}

// A status the page doesn't know, from an edited or outdated URL, opens the default tab.
function readPageFilters(config) {
	const filters = readFilters(window.location.search);
	const known = filters.status === 'all' || config.statuses.some((status) => status.value === filters.status);
	return known ? filters : { ...filters, status: DEFAULT_FILTERS.status };
}

// The view lives in the query string. An old edit link keeps its path until its drawer closes,
// so a reload still opens its entry.
function replaceSearch(filters) {
	window.history.replaceState(window.history.state, '', `${window.location.pathname}${filtersToSearch(filters)}`);
}

function FilmImpactManager({ config }) {
	const [filters, setFilters] = useState(() => readPageFilters(config));
	const entries = useEntries(config.apiUrl, filters);
	const saveEntry = useSaveEntry(config.apiUrl, filters);
	const savingUids = useSavingUids();
	const removeEntry = useDeleteEntry(config.apiUrl, listKeyFor(filters));
	const [toast, setToast] = useState(null);
	const [rowQuestion, setRowQuestion] = useState(null);
	const [openUid, setOpenUid] = useState(config.openUid);
	// The row a manager opened, so the drawer keeps its entry, and the draft in it, if a list
	// reload drops the row before the entry's own request answers.
	const [openedRow, setOpenedRow] = useState(null);
	const results = entries.data?.results ?? [];
	const listedEntry = results.find((row) => row.uid === openUid);
	// The entry's own request waits for the list, which usually holds it, but not for a list that failed.
	const linkedEntry = useEntry(config.apiUrl, openUid, { enabled: !entries.isPending && !listedEntry });
	const openEntry = listedEntry ?? linkedEntry.data ?? (openedRow?.uid === openUid ? openedRow : null);
	// Only a 404 means the entry is gone; any other failure can be tried again.
	const linkError = openUid && linkedEntry.isError ? linkedEntry.error : null;
	const missingEntry = linkError?.status === 404;
	const entryLoadFailed = Boolean(linkError) && !missingEntry;
	const counts = entries.data?.counts ?? {};
	// Rows can't change status while a save is on its way, or while the previous view's rows stay
	// on screen as the next one loads.
	const rowActionsOff = savingUids.length > 0 || entries.isPlaceholderData;
	// Until a row's save is in, its drawer would open the entry as it was before.
	const reviewOff = (row) => savingUids.includes(row.uid);
	const total = entries.data?.count ?? 0;
	const categoryLabels = Object.fromEntries(config.categories.map((category) => [category.value, category.label]));
	const statusLabels = Object.fromEntries(config.statuses.map((status) => [status.value, status.label]));
	const tabs = [...config.statuses, { value: 'all', label: 'All' }].map((status) => ({
		...status,
		count: counts[status.value],
	}));

	function changeFilters(patch) {
		const next = { ...filters, page: 1, ...patch };
		setFilters(next);
		replaceSearch(next);
	}

	// A page past the end, from an old URL or after deletes, starts again from page 1.
	const pageGone = entries.isError && entries.error?.status === 404 && filters.page > 1;
	useEffect(() => {
		if (!pageGone) return;
		const next = { ...filters, page: 1 };
		setFilters(next);
		replaceSearch(next);
	}, [pageGone, filters]);

	function openReview(row) {
		setOpenedRow(row);
		setOpenUid(row.uid);
	}

	// An old edit link leaves its URL when its drawer closes, so a reload shows the list.
	function closeDrawer() {
		setOpenUid(null);
		setOpenedRow(null);
		if (window.location.pathname !== config.pageUrl) {
			window.history.replaceState(window.history.state, '', `${config.pageUrl}${filtersToSearch(filters)}`);
		}
	}

	async function deleteOpenEntry(entry) {
		await removeEntry.mutateAsync(entry);
		closeDrawer();
		setToast({ message: `Deleted “${entry.title}”` });
		// The row's Review button is gone, so focus goes to the selected tab once the drawer has closed.
		window.setTimeout(() => document.getElementById(`film-impact-tab-${filters.status}`)?.focus(), 0);
	}

	// A row asks before it calls this, so the message that follows offers no undo. The message
	// follows this save's own promise: callbacks given to mutate follow only the latest save.
	function setRowStatus(row, status) {
		const [done, verb] = STATUS_VERBS[status];
		saveEntry.mutateAsync({ entry: row, changes: { status } }).then(
			() => setToast({ message: `${done} “${row.title}”` }),
			() => setToast({ tone: 'danger', message: `Couldn’t ${verb} “${row.title}”. Try again.` })
		);
	}

	function saveFromDrawer(entry, changes) {
		return saveEntry.mutateAsync({ entry, changes });
	}

	const columns = [
		{
			key: 'category',
			label: 'Category',
			render: (row) => <CategoryEmblem category={row.category} label={categoryLabels[row.category]} />,
		},
		{
			key: 'title',
			label: 'Entry',
			className: 'max-w-[300px] max-sm:block max-sm:max-w-none max-sm:py-1',
			// The film, linked to its page, and the submitter sit under the title, so a row says
			// which film the screening or feature is about.
			render: (row) => (
				<div className="flex min-w-0 flex-col items-start gap-0.5">
					<button
						type="button"
						disabled={reviewOff(row)}
						onClick={() => openReview(row)}
						className="body-body-14-bold line-clamp-2 rounded-[2px] border-0 bg-transparent p-0 text-left text-text-strong enabled:cursor-pointer enabled:hover:underline"
					>
						{row.title}
					</button>
					<p className="body-body-12-regular m-0 text-text-muted">
						<a
							href={row.media.url}
							className="body-body-12-medium text-text-link hover:text-text-link-hover"
						>
							{filmTitle(row.media)}
						</a>
						{' · '}
						{row.user.username}
					</p>
				</div>
			),
		},
		{
			key: 'event_date',
			label: 'Event date',
			mobileLabel: true,
			className: 'whitespace-nowrap text-text-muted',
			// Newer entries keep the year; only older ones, and moderators, set an exact day.
			render: (row) => (row.event_date ? formatDate(row.event_date) : (row.year ?? '—')),
		},
		{
			key: 'status',
			label: 'Status',
			mobileLabel: true,
			render: (row) => <StatusPill tone={STATUS_TONES[row.status]}>{statusLabels[row.status]}</StatusPill>,
		},
		{
			key: 'actions',
			label: 'Actions',
			align: 'right',
			className: 'max-sm:justify-end max-sm:pt-2',
			render: (row) => (
				<div className="flex justify-end gap-1">
					{row.status === 'waiting_approval' ? (
						<>
							<RowStatusButton
								label={`Approve ${row.title}`}
								icon="check"
								toneClassName={APPROVE_FILL}
								disabled={rowActionsOff}
								onClick={() => setRowQuestion({ row, status: 'approved' })}
							/>
							<RowStatusButton
								label={`Reject ${row.title}`}
								icon="close"
								toneClassName={DANGER_FILL}
								disabled={rowActionsOff}
								onClick={() => setRowQuestion({ row, status: 'rejected' })}
							/>
						</>
					) : null}
					<ManageButton
						variant="secondary"
						size="sm"
						icon={<Icon name="eye" size={20} decorative />}
						disabled={reviewOff(row)}
						onClick={() => openReview(row)}
					>
						REVIEW
					</ManageButton>
				</div>
			),
		},
	];

	const activeTab = tabs.find((tab) => tab.value === filters.status);
	let resultsState = null;
	if (entries.isPending) resultsState = 'loading';
	else if (entries.isError) resultsState = 'error';
	else if (results.length === 0) resultsState = 'empty';

	return (
		<div className="flex flex-col gap-6 px-4 py-8 text-text max-sm:gap-4 sm:px-8">
			<ManagePageHeader
				title="Film Impact"
				description="Review the screenings, features, and classroom uses that viewers report. Approved entries appear in the Community Impact section of each film."
			/>

			<ManageStatusTabs
				label="Status"
				idPrefix="film-impact-tab"
				tabs={tabs}
				value={filters.status}
				onChange={(status) => changeFilters({ status })}
				panelId={RESULTS_ID}
			/>

			<FilmImpactFilters filters={filters} categories={config.categories} onChange={changeFilters} />

			<section
				id={RESULTS_ID}
				role="tabpanel"
				aria-labelledby={`film-impact-tab-${filters.status}`}
				className="min-w-0 overflow-hidden rounded-lg border border-border-subtle bg-bg-surface-raised"
			>
				{resultsState ? (
					<ManageResultsState
						state={resultsState}
						emptyTitle={`Nothing in ${activeTab ? activeTab.label.toLowerCase() : 'this view'}`}
						emptyHint="Change the status tab or clear a filter."
						errorTitle="The entries didn’t load."
						onRetry={() => entries.refetch()}
					/>
				) : (
					<ManageTable
						caption="Impact entries"
						columns={columns}
						rows={results}
						rowKey={(row) => row.uid}
						isRowSelected={(row) => row.uid === openEntry?.uid}
					/>
				)}
				<ManagePagination
					shown={results.length}
					total={total}
					page={filters.page}
					totalPages={Math.max(1, Math.ceil(total / config.pageSize))}
					onPageChange={(page) => changeFilters({ page })}
				/>
			</section>

			<ReviewDrawer
				entry={openEntry}
				config={config}
				onClose={closeDrawer}
				onSave={saveFromDrawer}
				onDelete={deleteOpenEntry}
			/>

			{rowQuestion ? (
				<ReviewConfirmDialog
					title={ROW_QUESTIONS[rowQuestion.status].title}
					message={ROW_QUESTIONS[rowQuestion.status].message(rowQuestion.row.title)}
					cancelLabel="CANCEL"
					confirmLabel={ROW_QUESTIONS[rowQuestion.status].confirmLabel}
					confirmClassName={ROW_QUESTIONS[rowQuestion.status].confirmClassName}
					onCancel={() => setRowQuestion(null)}
					onConfirm={() => {
						setRowQuestion(null);
						setRowStatus(rowQuestion.row, rowQuestion.status);
					}}
				/>
			) : null}

			{missingEntry ? (
				<ManageToast tone="danger" message="That entry no longer exists." onDismiss={closeDrawer} />
			) : entryLoadFailed ? (
				<ManageToast
					tone="danger"
					message="That entry didn’t load."
					actionLabel="TRY AGAIN"
					onAction={() => linkedEntry.refetch()}
					onDismiss={closeDrawer}
				/>
			) : toast ? (
				<ManageToast message={toast.message} tone={toast.tone} onDismiss={() => setToast(null)} />
			) : null}
		</div>
	);
}

export function ManageFilmImpactPage({ config }) {
	const pageConfig = config ?? readManageFilmImpactConfig();
	const [queryClient] = useState(createFilmImpactQueryClient);
	return (
		<QueryClientProvider client={queryClient}>
			<FilmImpactManager config={pageConfig} />
		</QueryClientProvider>
	);
}
