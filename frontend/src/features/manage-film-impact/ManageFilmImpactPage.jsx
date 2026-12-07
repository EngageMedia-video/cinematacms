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
import { ReviewDrawer, STATUS_TONES } from './components/ReviewDrawer';
import { DEFAULT_FILTERS, readFilters, filtersToSearch } from './filters';
import { formatDate } from './formatDate';
import { listKeyFor, useDeleteEntry, useEntries, useEntry, useSaveEntry } from './hooks';
import { readManageFilmImpactConfig } from './pageConfig';
import { createFilmImpactQueryClient } from './queryClient';

const RESULTS_ID = 'film-impact-results';
const STATUS_VERBS = { approved: ['Approved', 'approve'], rejected: ['Rejected', 'reject'] };
const ROW_ICON_BUTTON =
	'inline-flex size-9 cursor-pointer items-center justify-center rounded-ds-4 border border-border bg-bg-surface-raised text-text-muted transition-colors max-sm:size-11';

function RowStatusButton({ label, icon, hoverClassName, onClick, disabled }) {
	return (
		<button
			type="button"
			aria-label={label}
			disabled={disabled}
			className={`${ROW_ICON_BUTTON} ${hoverClassName} disabled:cursor-not-allowed disabled:opacity-45`}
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

function FilmImpactManager({ config }) {
	const [filters, setFilters] = useState(() => readPageFilters(config));
	const entries = useEntries(config.apiUrl, filters);
	const saveEntry = useSaveEntry(config.apiUrl, filters);
	const removeEntry = useDeleteEntry(config.apiUrl, listKeyFor(filters));
	const [toast, setToast] = useState(null);
	const [openUid, setOpenUid] = useState(config.openUid);
	const results = entries.data?.results ?? [];
	const listedEntry = results.find((row) => row.uid === openUid);
	const linkedEntry = useEntry(config.apiUrl, openUid, { enabled: entries.isSuccess && !listedEntry });
	const openEntry = listedEntry ?? linkedEntry.data ?? null;
	// Only a 404 means the entry is gone; any other failure can be tried again.
	const linkError = openUid && linkedEntry.isError ? linkedEntry.error : null;
	const missingEntry = linkError?.status === 404;
	const entryLoadFailed = Boolean(linkError) && !missingEntry;
	const counts = entries.data?.counts ?? {};
	const total = entries.data?.count ?? 0;
	const categoryLabels = Object.fromEntries(config.categories.map((category) => [category.value, category.label]));
	const statusLabels = Object.fromEntries(config.statuses.map((status) => [status.value, status.label]));
	const tabs = [...config.statuses, { value: 'all', label: 'All' }].map((status) => ({
		...status,
		count: counts[status.value],
	}));

	// An Undo offer is for a row in the view it was made in, so a new view drops it.
	function changeFilters(patch) {
		const next = { ...filters, page: 1, ...patch };
		setFilters(next);
		setToast((current) => (current?.undo ? null : current));
		window.history.replaceState(window.history.state, '', `${config.pageUrl}${filtersToSearch(next)}`);
	}

	// A page past the end, from an old URL or after deletes, starts again from page 1.
	const pageGone = entries.isError && entries.error?.status === 404 && filters.page > 1;
	useEffect(() => {
		if (!pageGone) return;
		const next = { ...filters, page: 1 };
		setFilters(next);
		window.history.replaceState(window.history.state, '', `${config.pageUrl}${filtersToSearch(next)}`);
	}, [pageGone, filters, config.pageUrl]);

	// An old edit link leaves its URL when its drawer closes, so a reload shows the list.
	function closeDrawer() {
		setOpenUid(null);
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

	function setRowStatus(row, status, { isUndo = false } = {}) {
		const [done, verb] = STATUS_VERBS[status] ?? [];
		saveEntry.mutate(
			{ entry: row, changes: { status } },
			{
				onSuccess: () =>
					setToast(
						isUndo
							? null
							: { message: `${done} “${row.title}”`, undo: { uid: row.uid, status: row.status } }
					),
				onError: () =>
					setToast({
						tone: 'danger',
						message: isUndo
							? `Couldn’t undo the change to “${row.title}”. Try again.`
							: `Couldn’t ${verb} “${row.title}”. Try again.`,
					}),
			}
		);
	}

	// A save from the drawer outdates an Undo offer for the same entry; a failed save leaves it.
	async function saveFromDrawer(entry, changes) {
		const saved = await saveEntry.mutateAsync({ entry, changes });
		setToast((current) => (current?.undo?.uid === entry.uid ? null : current));
		return saved;
	}

	function undoLastChange() {
		const row = results.find((item) => item.uid === toast.undo.uid);
		if (row) setRowStatus(row, toast.undo.status, { isUndo: true });
		else setToast(null);
	}

	const columns = [
		{
			key: 'category',
			label: 'Category',
			render: (row) => <CategoryEmblem category={row.category} label={categoryLabels[row.category]} />,
		},
		{
			key: 'title',
			label: 'Title',
			className: 'max-w-[300px] max-sm:block max-sm:max-w-none max-sm:py-1',
			render: (row) => (
				<button
					type="button"
					onClick={() => setOpenUid(row.uid)}
					className="body-body-14-bold line-clamp-2 cursor-pointer rounded-[2px] border-0 bg-transparent p-0 text-left text-text-strong hover:underline"
				>
					{row.title}
				</button>
			),
		},
		{
			key: 'event_date',
			label: 'Event date',
			mobileLabel: true,
			className: 'whitespace-nowrap text-text-muted',
			render: (row) => formatDate(row.event_date),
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
								hoverClassName="hover:bg-bg-success-subtle hover:text-text-success"
								disabled={saveEntry.isPending}
								onClick={() => setRowStatus(row, 'approved')}
							/>
							<RowStatusButton
								label={`Reject ${row.title}`}
								icon="close"
								hoverClassName="hover:bg-bg-danger-subtle hover:text-text-danger"
								disabled={saveEntry.isPending}
								onClick={() => setRowStatus(row, 'rejected')}
							/>
						</>
					) : null}
					<ManageButton variant="secondary-outline" size="sm" onClick={() => setOpenUid(row.uid)}>
						Review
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

			{missingEntry ? (
				<ManageToast tone="danger" message="That entry no longer exists." onDismiss={closeDrawer} />
			) : entryLoadFailed ? (
				<ManageToast
					tone="danger"
					message="That entry didn’t load."
					actionLabel="Try again"
					onAction={() => linkedEntry.refetch()}
					onDismiss={closeDrawer}
				/>
			) : toast ? (
				<ManageToast
					message={toast.message}
					tone={toast.tone}
					actionLabel={toast.undo ? 'Undo' : undefined}
					onAction={undoLastChange}
					onDismiss={() => setToast(null)}
				/>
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
